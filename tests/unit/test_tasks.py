"""Tests for tasks: opening the app, running here, waiting, the worker's child process, backups."""

import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from helpers.alerts import FakeSender, alerts_environ
from helpers.app import dead_run, make_app, make_config_dir, running_worker, write_output
from helpers.engine import build_registry
from helpers.repos import onboard_tool_repo, repo_entry, write_contract_dir, write_repo, write_tool_repo
from project_action_hub import bootstrap, tasks
from project_action_hub.core.exceptions import (
    InvalidRequestError,
    OutputNotFoundError,
    RepoNotFoundError,
    StorageUnavailableError,
    UnknownTaskError,
)
from project_action_hub.core.logging import LogContext, shutdown_logging
from project_action_hub.core.tasking import EXIT_BUSY, EXIT_OK, RunStatus
from project_action_hub.core.tasking.locks import FileLock, release_all
from project_action_hub.tasks import runs
from project_action_hub.tasks.app import internals

CTX = LogContext.start("trk-tasks")


def test_registry_declares_repo_task_internal_without_its_own_timeout() -> None:
    spec = tasks.REGISTRY.get("repo-task")
    assert spec.supports_dry_run
    assert (spec.exclusive, spec.timeout_seconds, spec.internal) == (False, 0, True)


def test_read_config_creates_no_folders(tmp_path: Path) -> None:
    # Arrange
    folder = make_config_dir(tmp_path)

    # Act
    config = tasks.read_config(config_dir=folder, environ={})

    # Assert
    assert config.settings.server.api_port == 8000
    assert not (tmp_path / "var" / "metadata").exists()


def test_open_app_creates_database_and_starts_logging(tmp_path: Path) -> None:
    # Arrange
    folder = make_config_dir(tmp_path)

    # Act
    app = tasks.open_app(config_dir=folder, environ={}, overrides={"app.name": "renamed"})
    CTX.info("hello", "test.hello")
    shutdown_logging()

    # Assert
    assert app.config.settings.app.name == "renamed"
    assert (app.config.paths.metadata_dir / "app.db").is_file()
    assert "hello" in (app.config.paths.logs_dir / "app.log").read_text(encoding="utf-8")


def test_run_here_runs_the_run_in_this_process(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    run = app.queue.submit("greet", ctx=CTX)

    # Act
    code = tasks.run_here(app, run.run_id)

    # Assert
    record = app.queue.get(run.run_id)
    assert (code, record.status) == (EXIT_OK, RunStatus.SUCCEEDED)
    assert record.worker_id is not None
    assert record.worker_id.startswith("console-")


def scoped_config_dir(tmp_path: Path) -> Path:
    """A config folder with the scope alpha, whose file names the app alpha-app."""
    folder = make_config_dir(tmp_path)
    (folder / "scopes").mkdir()
    (folder / "scopes" / "alpha.json").write_text('{"app": {"name": "alpha-app"}}', encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("options", "name"),
    [
        ({"environ": {}}, "alpha-app"),
        ({"environ": {}, "overrides": {"app.name": "overridden"}}, "overridden"),
        ({"environ": {"APP__APP__NAME": "from-variable"}}, "from-variable"),
    ],
    ids=["scope_file", "overrides", "environ"],
)
def test_run_here_scoped_run_keeps_the_app_s_overrides_and_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], name: str
) -> None:
    # Arrange: a variable of this process, which an app given its own environ must not see
    monkeypatch.setenv("APP__APP__NAME", "from-this-process")
    folder = scoped_config_dir(tmp_path)
    app = tasks.open_app(config_dir=folder, configure_logs=False, registry=build_registry(), **options)
    run = app.queue.submit("per-scope", scope="alpha", ctx=CTX)

    # Act
    tasks.run_here(app, run.run_id)

    # Assert
    assert app.queue.get(run.run_id).result == name


def test_open_app_secrets_in_variables_are_not_in_the_engine_s_repr(tmp_path: Path) -> None:
    # Act
    app = tasks.open_app(
        config_dir=make_config_dir(tmp_path),
        environ={"SOME_PASSWORD": "made-up-secret"},
        configure_logs=False,
    )

    # Assert
    assert "made-up-secret" not in repr(app)
    assert "load_scope" not in repr(app)


def test_run_here_slots_busy_leaves_the_run_queued(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    run = app.queue.submit("greet", ctx=CTX)
    taken = internals(app).engine.locks.slots.acquire(exclusive=False)
    assert taken is not None

    # Act
    code = tasks.run_here(app, run.run_id)
    release_all(taken)

    # Assert
    assert (code, app.queue.get(run.run_id).status) == (EXIT_BUSY, RunStatus.QUEUED)


def queue_make(app: tasks.App) -> str:
    return tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=CTX).run_id


def test_run_here_busy_repository_leaves_the_run_queued(tmp_path: Path) -> None:
    # Arrange: a live worker runs an exclusive task of the repository, and a slot is free
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, max_concurrent=2)
    internals(app).engine.store.claim(queue_make(app), worker_id="w-live", host="h")
    run_id = queue_make(app)

    # Act
    with FileLock(internals(app).engine.locks.worker_lock_path("w-live")).hold(5):
        code = tasks.run_here(app, run_id)

    # Assert
    record = app.queue.get(run_id)
    assert (code, record.status, record.attempt) == (EXIT_BUSY, RunStatus.QUEUED, 0)


def test_run_here_dead_run_of_the_repository_is_abandoned_not_busy(tmp_path: Path) -> None:
    # Arrange: the run's process and its worker are gone, and no worker is running to notice
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)
    dead = queue_make(app)
    internals(app).engine.store.claim(dead, worker_id="w-dead", host="h")
    run_id = queue_make(app)

    # Act
    code = tasks.run_here(app, run_id)

    # Assert
    assert (code, app.queue.get(run_id).status) == (EXIT_OK, RunStatus.SUCCEEDED)
    assert app.queue.get(dead).error_code == "abandoned"


def test_run_here_run_not_queued_is_busy(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    run = app.queue.submit("greet", ctx=CTX)
    app.queue.cancel(run.run_id, ctx=CTX)

    # Act / Assert
    assert tasks.run_here(app, run.run_id) == EXIT_BUSY


def test_wait_for_returns_when_finished_or_timed_out(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    finished = app.queue.submit("greet", ctx=CTX)
    app.queue.cancel(finished.run_id, ctx=CTX)
    waiting = app.queue.submit("greet", ctx=CTX)

    # Act
    done = tasks.wait_for(app, finished.run_id)
    timed_out = tasks.wait_for(app, waiting.run_id, timeout=0.1)

    # Assert
    assert done.status is RunStatus.CANCELLED
    assert timed_out.status is RunStatus.QUEUED


def test_child_command_and_environment_pin_the_loaded_config(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)

    # Act
    command = tasks.child_command()
    env = tasks.child_environment(app.config, {"PATH": "x", "APP_ENV": "prod"})

    # Assert
    assert command[1:] == ["-m", "project_action_hub", "run-claimed"]
    assert env == {"PATH": "x", "APP_ENV": "dev", "APP_CONFIG_DIR": str(app.config.config_dir)}


def test_run_claimed_executes_with_the_run_s_own_log_files(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    run = app.queue.submit("greet", ctx=CTX)
    internals(app).engine.store.claim(run.run_id, worker_id="w", host="h")
    environ = {"APP_CONFIG_DIR": str(app.config.config_dir)}

    # Act
    code = tasks.run_claimed(run.run_id, environ=environ)
    shutdown_logging()

    # Assert
    assert (code, app.queue.get(run.run_id).status) == (EXIT_OK, RunStatus.SUCCEEDED)
    assert (app.config.paths.logs_dir / f"{run.run_id}.log").stat().st_size > 0
    assert not (app.config.paths.logs_dir / "app.log").exists()


def test_run_claimed_scoped_run_keeps_the_given_variables(tmp_path: Path) -> None:
    # Arrange
    folder = scoped_config_dir(tmp_path)
    environ = {"APP_CONFIG_DIR": str(folder), "APP__APP__NAME": "from-variable"}
    app = tasks.open_app(environ=environ, configure_logs=False, registry=build_registry())
    run = app.queue.submit("per-scope", scope="alpha", ctx=CTX)
    internals(app).engine.store.claim(run.run_id, worker_id="w", host="h")

    # Act
    tasks.run_claimed(run.run_id, environ=environ, registry=build_registry())
    shutdown_logging()

    # Assert
    assert app.queue.get(run.run_id).result == "from-variable"


def test_backup_database_to_a_file_or_a_folder(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    app.queue.submit("greet", ctx=CTX)
    folder = tmp_path / "backups"
    folder.mkdir()

    # Act
    to_file = tasks.backup_database(app, tmp_path / "copies" / "app.db")
    to_folder = tasks.backup_database(app, folder)

    # Assert
    assert to_folder.parent == folder
    assert to_folder.name.startswith("app-")
    for path in (to_file, to_folder):
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM task_runs").fetchone()[0] == 1


@pytest.mark.integration
def test_run_worker_starts_each_run_in_its_own_process(tmp_path: Path) -> None:
    # Arrange: the worker starts `python -m project_action_hub run-claimed <run_id>`, which loads the same config and
    # the app's own tasks (not the tests' sample task), so the run is a repository task
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, poll_seconds=0.05)
    run = tasks.queue_repo_task(app, "Tool-Repo", "hello", ctx=CTX)
    stop = threading.Event()
    worker = threading.Thread(target=tasks.run_worker, args=(app, stop), kwargs={"ctx": CTX})

    # Act
    worker.start()
    record = tasks.wait_for(app, run.run_id, timeout=60)
    stop.set()
    worker.join(30)

    # Assert
    assert record.status is RunStatus.SUCCEEDED
    assert record.pid not in (None, os.getpid())
    assert not worker.is_alive()


def test_run_worker_sends_the_alert_of_a_run_the_console_found_dead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: reading runs recorded the end, with no worker running; two workers start later
    sender = FakeSender()
    monkeypatch.setattr(bootstrap, "build_webhook_sender", lambda: sender)
    folder = make_config_dir(tmp_path)
    app = tasks.open_app(config_dir=folder, environ=alerts_environ("discord"), configure_logs=False)
    run_id = dead_run(app, app.queue.submit("greet", ctx=CTX))
    tasks.record_dead_runs(app, CTX)
    sent_before = len(sender.posts)
    stop = threading.Event()
    workers = [threading.Thread(target=tasks.run_worker, args=(app, stop), kwargs={"ctx": CTX}) for _ in range(2)]

    # Act
    for worker in workers:
        worker.start()
    deadline = time.monotonic() + 30
    while not sender.posts and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.3)  # several more passes of both
    stop.set()
    for worker in workers:
        worker.join(30)

    # Assert
    assert sent_before == 0
    assert len(sender.posts) == 1
    assert run_id in sender.posts[0][1]["embeds"][0]["description"]


def test_open_app_custom_registry_is_used(tmp_path: Path) -> None:
    app = make_app(tmp_path, registry=build_registry())
    assert internals(app).engine.registry.find("echo") is not None


# Repository tasks


def test_queue_repo_task_queues_a_repo_task_run(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)

    # Act
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 2}, ctx=CTX, dry_run=True, priority=4, source="t")

    # Assert
    assert (run.task, run.status, run.dry_run, run.priority, run.exclusive) == (
        "repo-task",
        RunStatus.QUEUED,
        True,
        4,
        False,
    )
    assert run.params == {"repo": "Tool-Repo", "task": "make", "inputs": {"count": 2}}
    assert (app.config.paths.metadata_dir / "manifests" / "Tool-Repo.json").is_file()
    assert tasks.repo_progress(app, run.run_id) is None  # not started


def test_queue_repo_task_only_exclusive_tasks_get_the_repository_s_lock_key(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)

    # Act
    exclusive = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 2}, ctx=CTX)
    shared = tasks.queue_repo_task(app, "Tool-Repo", "hello", ctx=CTX)

    # Assert
    assert (exclusive.lock_key, shared.lock_key) == ("repo:Tool-Repo", "")


@pytest.mark.parametrize(
    ("repo", "task", "inputs", "dry_run", "error", "message"),
    [
        pytest.param("Nope", "make", {}, False, RepoNotFoundError, "No onboarded repository 'Nope'", id="no-repo"),
        pytest.param("Tool-Repo", "nope", {}, False, UnknownTaskError, "has no task 'nope'", id="no-task"),
        pytest.param("Tool-Repo", "make", {"count": -1}, False, InvalidRequestError, "less than the minimum", id="bad"),
        pytest.param("Tool-Repo", "hello", {}, True, InvalidRequestError, "hello has no dry run", id="no-dry-run"),
    ],
)
def test_queue_repo_task_bad_request_raises_and_queues_nothing(  # noqa: PLR0913, PLR0917 - one per parameter
    tmp_path: Path, repo: str, task: str, inputs: dict[str, object], dry_run: bool, error: type[Exception], message: str
) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)

    # Act / Assert
    with pytest.raises(error, match=message):
        tasks.queue_repo_task(app, repo, task, inputs, ctx=CTX, dry_run=dry_run)
    assert app.queue.queued() == []


def test_queue_repo_task_unusable_manifest_raises(tmp_path: Path) -> None:
    # Arrange
    root = write_repo(tmp_path / "broken", "not json")
    write_contract_dir(tmp_path / "contract", [repo_entry(root, "Broken")])
    app = make_app(tmp_path)

    # Act / Assert
    with pytest.raises(InvalidRequestError, match="Broken's manifest can't be used"):
        tasks.queue_repo_task(app, "Broken", "make", ctx=CTX)


# A repository run's output


def test_repo_output_reads_the_chosen_stream(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=CTX)
    write_output(app, run.run_id, stdout=b"1\n2\n3\n", stderr=b"oops\n")

    # Act
    tail = tasks.repo_output_tail(app, run, tasks.OutputStream.STDOUT, max_lines=2)
    text = "".join(tasks.repo_output_text(app, run, tasks.OutputStream.STDERR))

    # Assert
    assert (tail.text, tail.size, tail.truncated) == ("2\n3", 6, True)
    assert text == "oops\n"


def test_repo_output_of_a_run_without_files_isnt_found(tmp_path: Path) -> None:
    # Arrange: a repository run that hasn't started, and another task's run with a file of that name
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)
    waiting = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=CTX)
    other = app.queue.submit("greet", ctx=CTX)
    write_output(app, other.run_id, stdout=b"not the hub's to show")

    # Act / Assert
    for read in (tasks.repo_output_tail, tasks.repo_output_text):
        with pytest.raises(OutputNotFoundError, match="has no stdout file"):
            read(app, waiting, tasks.OutputStream.STDOUT)
        with pytest.raises(OutputNotFoundError, match="isn't a repository task run"):
            read(app, other, tasks.OutputStream.STDOUT)


def test_repo_output_file_that_cant_be_opened_isnt_found(tmp_path: Path) -> None:
    # Arrange: a folder in the file's place, which can't be opened as a file on any system
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=CTX)
    (write_output(app, run.run_id) / "stdout.txt").mkdir()

    # Act / Assert
    with pytest.raises(OutputNotFoundError, match="stdout file can't be read"):
        tasks.repo_output_tail(app, run, tasks.OutputStream.STDOUT)


def test_worker_count_ignores_console_runs(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)

    # Act
    with running_worker(app, "console-pc-1"):
        console_only = tasks.worker_count(app)
        with running_worker(app):
            with_worker = tasks.worker_count(app)

    # Assert
    assert (console_only, with_worker, tasks.worker_count(app)) == (0, 1, 0)


def test_worker_command_names_the_config_only_when_it_isnt_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    folder = make_config_dir(tmp_path / "my hub")
    plain = tasks.open_app(config_dir=folder, environ={}, configure_logs=False)
    prod = tasks.open_app(config_dir=folder, environment="prod", environ={}, configure_logs=False)

    # Act
    elsewhere = tasks.worker_command(plain)
    monkeypatch.chdir(tmp_path / "my hub")

    # Assert
    assert elsewhere == f'uv run python -m project_action_hub --config-dir "{folder}" worker'
    assert tasks.worker_command(plain) == "uv run python -m project_action_hub worker"
    assert tasks.worker_command(prod) == "uv run python -m project_action_hub --env prod worker"


def test_record_dead_runs_abandons_only_runs_whose_worker_is_gone(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    dead = dead_run(app, app.queue.submit("greet", ctx=CTX))
    alive = app.queue.submit("greet", ctx=CTX).run_id
    internals(app).engine.store.claim(alive, worker_id="w-live", host="h")

    # Act
    with running_worker(app):
        tasks.record_dead_runs(app, CTX)
        first = app.queue.get(dead)
        tasks.record_dead_runs(app, CTX)

    # Assert
    assert (first.status, first.error_code) == (RunStatus.FAILED, "abandoned")
    assert app.queue.get(dead) == first
    assert app.queue.get(alive).status is RunStatus.RUNNING


def test_record_dead_runs_busy_database_is_logged_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    app = make_app(tmp_path)

    def locked(*_: object, **__: object) -> None:
        raise StorageUnavailableError("database is locked")

    monkeypatch.setattr(runs, "reconcile_orphans", locked)

    # Act
    with caplog.at_level("WARNING"):
        tasks.record_dead_runs(app, CTX)

    # Assert
    assert "database is locked" in caplog.text


def test_wait_for_returns_when_the_run_died_with_its_worker(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    run_id = dead_run(app, app.queue.submit("greet", ctx=CTX))

    # Act
    record = tasks.wait_for(app, run_id, timeout=5)

    # Assert
    assert (record.status, record.error_code) == (RunStatus.FAILED, "abandoned")


# A repository's latest runs


def queue_hello(app: tasks.App, repo: str = "Tool-Repo") -> str:
    return tasks.queue_repo_task(app, repo, "hello", ctx=CTX).run_id


def two_repos(tmp_path: Path) -> tasks.App:
    entries = [repo_entry(write_tool_repo(tmp_path / name, name), name) for name in ("Tool-Repo", "Other-Repo")]
    write_contract_dir(tmp_path / "contract", entries)
    return make_app(tmp_path)


def test_last_runs_are_the_newest_whatever_their_status(tmp_path: Path) -> None:
    # Arrange: the newest run of each is still queued, so it has no repo_runs row
    app = two_repos(tmp_path)
    tasks.run_here(app, queue_make(app))
    make = queue_make(app)
    hello = queue_hello(app)
    app.queue.submit("greet", ctx=CTX)

    # Act
    by_repo = tasks.last_repo_runs(app, ["Tool-Repo", "Other-Repo"])
    by_task = tasks.last_task_runs(app, "Tool-Repo", ["make", "hello", "gone"])
    other = tasks.last_task_runs(app, "Other-Repo", ["make"])

    # Assert
    assert {name: run.run_id for name, run in by_repo.items()} == {"Tool-Repo": hello}
    assert {name: run.run_id for name, run in by_task.items()} == {"make": make, "hello": hello}
    assert other == {}
    assert tasks.last_repo_runs(app, []) == {}


def test_repo_runs_filters_by_task_and_status_newest_first(tmp_path: Path) -> None:
    # Arrange
    app = two_repos(tmp_path)
    first, second, hello = queue_make(app), queue_make(app), queue_hello(app)
    queue_hello(app, "Other-Repo")
    app.queue.cancel(first, ctx=CTX)

    def ids(task: str | None = None, *, statuses: tuple[RunStatus, ...] = (), limit: int = 9) -> list[str]:
        return [run.run_id for run in tasks.repo_runs(app, "Tool-Repo", task, statuses=statuses, limit=limit)]

    # Act / Assert
    assert ids() == [hello, second, first]
    assert ids(limit=1) == [hello]
    assert ids("make") == [second, first]
    assert ids(statuses=(RunStatus.CANCELLED, RunStatus.FAILED)) == [first]
    assert ids("make", statuses=(RunStatus.QUEUED,)) == [second]


def test_latest_runs_are_found_through_the_indexes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: explain every query the store runs, on an app with some history
    app = two_repos(tmp_path)
    queue_make(app)
    plans: list[str] = []

    class Explaining(sqlite3.Connection):
        def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
            if sql.startswith("SELECT"):
                plans.append(" | ".join(str(row[3]) for row in super().execute(f"EXPLAIN QUERY PLAN {sql}", *args)))
            return super().execute(sql, *args)

    def connect(path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path, factory=Explaining)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr("project_action_hub.core.db.store.connect", connect)

    # Act
    tasks.last_repo_runs(app, ["Tool-Repo"])
    tasks.last_task_runs(app, "Tool-Repo", ["make"])
    tasks.repo_runs(app, "Tool-Repo", limit=5)
    tasks.repo_runs(app, "Tool-Repo", "make", limit=5)

    # Assert: no query reads the whole history or sorts it
    indexes = ["ix_task_runs_repo", "ix_task_runs_repo_task", "ix_task_runs_repo", "ix_task_runs_repo_task"]
    assert len(plans) == len(indexes)
    for plan, index in zip(plans, indexes, strict=True):
        assert f"INDEX {index} (" in plan
        assert "SCAN task_runs" not in plan
        assert "TEMP B-TREE" not in plan


@pytest.mark.parametrize(
    ("fields", "attempts"),
    [
        pytest.param({}, 3, id="undeclared"),
        pytest.param({"retry": {"safe": True, "max_attempts": 2}}, 3, id="fewer-leaves-busy-retries"),
        pytest.param({"retry": {"safe": True, "max_attempts": 5}}, 5, id="more"),
    ],
)
def test_queue_repo_task_stores_the_most_attempts_the_run_may_need(
    tmp_path: Path, fields: dict[str, Any], attempts: int
) -> None:
    # Arrange
    onboard_tool_repo(tmp_path, **fields)
    app = make_app(tmp_path, max_attempts=3)

    # Act
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=CTX)

    # Assert
    assert run.max_attempts == attempts
