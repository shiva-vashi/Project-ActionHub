"""Tests for tasks.py: opening the app, running here, waiting, the worker's child process, backups."""

import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest

from helpers.app import make_app, make_config_dir
from helpers.engine import build_registry
from helpers.repos import onboard_tool_repo, repo_entry, write_contract_dir, write_repo
from project_action_hub import tasks
from project_action_hub.core.exceptions import RepoNotFoundError, UnknownTaskError
from project_action_hub.core.logging import LogContext, shutdown_logging
from project_action_hub.core.tasking import EXIT_BUSY, EXIT_OK, InvalidRequestError, RunStatus
from project_action_hub.core.tasking.locks import release_all

CTX = LogContext.start("trk-tasks")


def test_registry_declares_repo_task_internal_without_its_own_timeout() -> None:
    spec = tasks.REGISTRY.get("repo-task")
    assert spec.supports_dry_run
    assert (spec.exclusive, spec.timeout_seconds, spec.internal) == (False, 0, True)


def test_registry_declares_word_count() -> None:
    spec = tasks.REGISTRY.get("word-count")
    assert spec.supports_dry_run
    assert not spec.needs_scope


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
    run = app.queue.submit("word-count", ctx=CTX)

    # Act
    code = tasks.run_here(app, run.run_id)

    # Assert
    record = app.queue.get(run.run_id)
    assert (code, record.status) == (EXIT_OK, RunStatus.SUCCEEDED)
    assert record.worker_id is not None
    assert record.worker_id.startswith("console-")


def test_run_here_slots_busy_leaves_the_run_queued(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    run = app.queue.submit("word-count", ctx=CTX)
    taken = app.engine.locks.slots.acquire(exclusive=False)
    assert taken is not None

    # Act
    code = tasks.run_here(app, run.run_id)
    release_all(taken)

    # Assert
    assert (code, app.queue.get(run.run_id).status) == (EXIT_BUSY, RunStatus.QUEUED)


def test_run_here_run_not_queued_is_busy(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    run = app.queue.submit("word-count", ctx=CTX)
    app.queue.cancel(run.run_id, ctx=CTX)

    # Act / Assert
    assert tasks.run_here(app, run.run_id) == EXIT_BUSY


def test_wait_for_returns_when_finished_or_timed_out(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    finished = app.queue.submit("word-count", ctx=CTX)
    app.queue.cancel(finished.run_id, ctx=CTX)
    waiting = app.queue.submit("word-count", ctx=CTX)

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
    run = app.queue.submit("word-count", ctx=CTX)
    app.engine.store.claim(run.run_id, worker_id="w", host="h")
    environ = {"APP_CONFIG_DIR": str(app.config.config_dir)}

    # Act
    code = tasks.run_claimed(run.run_id, environ=environ)
    shutdown_logging()

    # Assert
    assert (code, app.queue.get(run.run_id).status) == (EXIT_OK, RunStatus.SUCCEEDED)
    assert (app.config.paths.logs_dir / "runs" / f"{run.run_id}.log").stat().st_size > 0
    assert not (app.config.paths.logs_dir / "app.log").exists()


def test_backup_database_to_a_file_or_a_folder(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path)
    app.queue.submit("word-count", ctx=CTX)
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
    # Arrange: the worker starts `python -m project_action_hub run-claimed <run_id>`, which loads the same config
    app = make_app(tmp_path, poll_seconds=0.05)
    run = app.queue.submit("word-count", ctx=CTX)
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


def test_open_app_custom_registry_is_used(tmp_path: Path) -> None:
    app = make_app(tmp_path, registry=build_registry())
    assert app.engine.registry.find("echo") is not None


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
