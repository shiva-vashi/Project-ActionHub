"""Tests for ops.repo_tasks: reading events files, storing progress, and running a repository task with a fake
command runner."""

import dataclasses
import itertools
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from helpers.app import make_app
from helpers.repos import onboard_tool_repo
from project_action_hub import tasks
from project_action_hub.bootstrap import build_repo_run_store, manifest_snapshot_dir
from project_action_hub.core.exceptions import StorageUnavailableError, TaskCancelledError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import RunRecord, RunStatus, TaskContext
from project_action_hub.core.tasking.locks import FileLock
from project_action_hub.ops.repo_tasks import (
    RepoRunError,
    RepoRunStore,
    RepoRunTools,
    RepoTaskParams,
    is_repo_task,
    outcome_of,
    repo_environment,
    run_repo_task,
    run_title,
)
from project_action_hub.ops.repo_tasks.events import EventProblem, EventReader
from project_action_hub.services.commands import Command, CommandResult, Watch
from project_action_hub.services.repos import read_snapshot
from project_action_hub.tasks import declarations
from project_action_hub.tasks.app import internals

CTX = LogContext.start("trk-repo-tasks")
TIME = "2026-12-17T06:00:00+05:30"

type Script = Callable[[Command, Watch], CommandResult]


@dataclass
class FakeRunner:
    """Runs `script` instead of a program; keeps every command it was given."""

    script: Script
    commands: list[Command] = field(default_factory=list)

    def run(self, command: Command, watch: Watch) -> CommandResult:
        self.commands.append(command)
        return self.script(command, watch)


class Ticks:
    """A monotonic clock that returns `values` in turn, then the last one forever."""

    def __init__(self, *values: float) -> None:
        self.values = list(values)

    def __call__(self) -> float:
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


def flaky(function: Callable[..., Any], fails: Callable[[int], bool], error: Exception) -> Callable[..., Any]:
    """`function`, except on the calls (counted from 1) for which `fails` is true: those raise `error`."""
    calls = itertools.count(1)

    def call(*args: Any, **kwargs: Any) -> Any:
        if fails(next(calls)):
            raise error
        return function(*args, **kwargs)

    return call


def failing(error: Exception) -> Callable[..., Any]:
    """A function that always raises `error`."""
    return flaky(print, lambda _: True, error)


def locked() -> StorageUnavailableError:
    return StorageUnavailableError("database is locked")


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]


def event(kind: str, run_id: str, **fields: Any) -> dict[str, Any]:
    return {"schema_version": "1", "time": TIME, "run_id": run_id, "event": kind, **fields}


def write_events(command: Command, *events: dict[str, Any] | str) -> None:
    with Path(command.env["ACTIONHUB_EVENTS_FILE"]).open("a", encoding="utf-8") as file:
        for line in events:
            file.write((line if isinstance(line, str) else json.dumps(line)) + "\n")


def exits(code: int, *, stdout: str = "", stderr: str = "") -> Script:
    def script(command: Command, watch: Watch) -> CommandResult:
        command.stdout.write_text(stdout, encoding="utf-8")
        command.stderr.write_text(stderr, encoding="utf-8")
        return CommandResult(exit_code=code)

    return script


@dataclass
class Harness:
    app: tasks.App
    root: Path
    tmp_path: Path

    @property
    def store(self) -> RepoRunStore:
        return build_repo_run_store(self.app.config)

    def context(
        self, task: str = "make", inputs: dict[str, Any] | None = None, *, dry_run: bool = False
    ) -> TaskContext:
        run = tasks.queue_repo_task(
            self.app,
            "Tool-Repo",
            task,
            {"count": 2} if inputs is None and task == "make" else inputs,
            ctx=CTX,
            dry_run=dry_run,
        )
        store = internals(self.app).engine.store
        claimed = store.claim(run.run_id, worker_id="worker-test", host="host")
        assert claimed is not None
        output = self.app.config.paths.output_dir / run.run_id
        output.mkdir(parents=True)
        return TaskContext(
            run=claimed, log=CTX, config=self.app.config, output_dir=output, tracker=store, clock=store.clock
        )

    def tools(
        self, script: Script, *, timeout: float = 0, monotonic: Callable[[], float] = lambda: 0.0
    ) -> RepoRunTools:
        return RepoRunTools(
            snapshot=read_snapshot(manifest_snapshot_dir(self.app.config), "Tool-Repo"),
            contract=self.app.repos.validator(),
            runner=FakeRunner(script),
            store=self.store,
            locks_dir=self.tmp_path / "locks",
            timeout_seconds=timeout,
            environ={
                "PATH": "/bin",
                "KEEP": "yes",
                "APP_ENV": "prod",
                "APP_CONFIG_DIR": "/hub",
                "app__logging__level": "x",
            },
            monotonic=monotonic,
        )


@pytest.fixture
def hub(tmp_path: Path) -> Harness:
    root = onboard_tool_repo(tmp_path)
    return Harness(app=make_app(tmp_path), root=root, tmp_path=tmp_path)


def params_of(ctx: TaskContext) -> RepoTaskParams:
    return RepoTaskParams.model_validate(ctx.run.params)


# The command's environment

VENV = str(Path("/hub/.venv"))
SCRIPTS = str(Path(VENV) / ("Scripts" if os.name == "nt" else "bin"))
WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="Windows ignores case in paths and variable names")


def environment_of(environ: dict[str, str], own_venv: str | None = VENV) -> dict[str, str]:
    """repo_environment() without the two variables that name the run."""
    env = repo_environment(environ, run_id="run-1", events_file=Path("events.jsonl"), own_venv=own_venv)
    return {name: value for name, value in env.items() if not name.startswith("ACTIONHUB_")}


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(SCRIPTS, id="as_is"),
        pytest.param(SCRIPTS + os.sep, id="trailing_separator"),
        pytest.param(f'"{SCRIPTS}"', id="quoted"),
        pytest.param(f'"{SCRIPTS}{os.sep}"', id="quoted_with_trailing_separator"),
        pytest.param(SCRIPTS.upper(), id="other_case", marks=WINDOWS_ONLY),
        pytest.param(SCRIPTS.replace(os.sep, "/"), id="forward_slashes"),
    ],
)
def test_repo_environment_removes_only_the_venv_scripts_folder_from_path(entry: str) -> None:
    # Arrange: a repeated entry, an empty one, a quoted one, and folders that only look like the scripts folder
    others = ["/tools", "", '"/with space/"', VENV, SCRIPTS + "-other", "/tools"]
    path = os.pathsep.join([entry, *others[:3], entry, *others[3:]])

    # Act
    env = environment_of({"PATH": path})

    # Assert
    assert env["PATH"].split(os.pathsep) == others


def test_repo_environment_drops_the_variables_that_name_the_venv() -> None:
    # Arrange
    environ = {
        "VIRTUAL_ENV": VENV,
        "VIRTUAL_ENV_PROMPT": "hub",
        "UV_PROJECT_ENVIRONMENT": VENV + os.sep,
        "UV_CACHE_DIR": "/cache",
    }

    # Act
    env = environment_of(environ)

    # Assert
    assert env == {"UV_CACHE_DIR": "/cache", "PYTHONIOENCODING": "utf-8"}


def test_repo_environment_keeps_a_uv_project_environment_that_isnt_the_hubs() -> None:
    # Act: a relative folder is each project's own
    env = environment_of({"UV_PROJECT_ENVIRONMENT": ".venv-win"})

    # Assert
    assert env["UV_PROJECT_ENVIRONMENT"] == ".venv-win"


def test_repo_environment_outside_a_venv_keeps_path_as_it_is() -> None:
    # Arrange
    path = os.pathsep.join(["/tools", SCRIPTS, ""])

    # Act
    env = environment_of({"PATH": path}, own_venv=None)

    # Assert
    assert env == {"PATH": path, "PYTHONIOENCODING": "utf-8"}


def test_repo_environment_removes_the_active_venv_when_the_hub_runs_outside_it() -> None:
    # Act
    env = environment_of({"VIRTUAL_ENV": VENV, "PATH": os.pathsep.join([SCRIPTS, "/tools"])}, own_venv=None)

    # Assert
    assert env == {"PATH": "/tools", "PYTHONIOENCODING": "utf-8"}


@WINDOWS_ONLY
def test_repo_environment_ignores_the_case_of_variable_names_on_windows() -> None:
    # Arrange
    environ = {"Path": os.pathsep.join([SCRIPTS, "/tools"]), "Virtual_Env": VENV, "PythonIoEncoding": "latin-1"}

    # Act
    env = environment_of(environ)

    # Assert
    assert env == {"Path": "/tools", "PythonIoEncoding": "latin-1"}


def test_repo_environment_keeps_the_output_encoding_already_set() -> None:
    # Act
    env = environment_of({"PYTHONIOENCODING": "utf-8:replace"})

    # Assert
    assert env == {"PYTHONIOENCODING": "utf-8:replace"}


# Running


def test_run_repo_task_runs_the_command_and_records_its_progress(hub: Harness) -> None:
    # Arrange
    ctx = hub.context(inputs={"count": 2, "code": 0}, dry_run=True)
    run_id = ctx.run.run_id

    def script(command: Command, watch: Watch) -> CommandResult:
        item = {"id": "trk-1", "name": "Kailash at dawn"}
        write_events(command, event("run.started", run_id), event("item.started", run_id, item=item))
        assert watch() is None
        write_events(
            command,
            event("item.finished", run_id, item={**item, "status": "succeeded"}, progress={"done": 1, "total": 2}),
            event("log", run_id, message="half way", level="warning"),
            event("run.finished", run_id, outcome="succeeded"),
        )
        return CommandResult(exit_code=0)

    tools = hub.tools(script)

    # Act
    result = run_repo_task(ctx, params_of(ctx), tools)
    progress = hub.store.get(run_id)

    # Assert
    assert result == {
        "repo": "Tool-Repo",
        "task": "make",
        "exit_code": 0,
        "outcome": "succeeded",
        "done": 1,
        "total": 2,
    }
    command = tools.runner.commands[0]  # type: ignore[attr-defined]
    assert command.argv[1:] == ["tool.py", "make", "2", "--code", "0", "--dry-run"]
    assert command.cwd == hub.root.resolve()
    assert command.env["ACTIONHUB_RUN_ID"] == run_id
    assert command.env["ACTIONHUB_EVENTS_FILE"] == str(ctx.output_dir / "events.jsonl")
    assert {k: v for k, v in command.env.items() if not k.startswith("ACTIONHUB_")} == {
        "PATH": "/bin",
        "KEEP": "yes",
        "PYTHONIOENCODING": "utf-8",
    }
    assert progress is not None
    assert (progress.done, progress.total, progress.reported_outcome, progress.outcome) == (
        1,
        2,
        "succeeded",
        "succeeded",
    )
    assert [(i.item_id, i.status, i.started_at, i.finished_at) for i in progress.items] == [
        ("trk-1", "succeeded", TIME, TIME)
    ]
    assert [(log.level, log.source, log.message) for log in progress.logs] == [("warning", "app", "half way")]


def test_run_repo_task_prints_only_task_returns_its_output(hub: Harness) -> None:
    # Arrange
    ctx = hub.context("hello", {})

    # Act
    result = run_repo_task(ctx, params_of(ctx), hub.tools(exits(0, stdout="hello there\n")))

    # Assert
    assert result["output"] == "hello there\n"
    assert (result["done"], result["total"]) == (None, None)


def test_run_repo_task_bad_event_lines_are_logged_and_skipped(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()
    run_id = ctx.run.run_id

    def script(command: Command, watch: Watch) -> CommandResult:
        write_events(
            command,
            "not json",
            json.dumps(event("run.progress", run_id)),  # no progress
            json.dumps(event("log", "another-run", message="hi")),
            json.dumps(event("run.progress", run_id, progress={"done": 3, "total": None})),
        )
        return CommandResult(exit_code=0)

    # Act
    run_repo_task(ctx, params_of(ctx), hub.tools(script))
    progress = hub.store.get(run_id)

    # Assert
    assert progress is not None
    assert progress.describe() == "3 done"
    messages = [log.message for log in progress.logs if log.level == "warning"]
    assert messages[0].startswith("events line 1: not JSON")
    assert messages[1] == "events line 2: (root): 'progress' is a required property"
    assert messages[2] == f"events line 3: run_id is 'another-run', not this run's {run_id!r}"


def test_run_repo_task_logs_problems_in_file_order(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()
    run_id = ctx.run.run_id

    def script(command: Command, watch: Watch) -> CommandResult:
        write_events(
            command,
            json.dumps(event("log", run_id, message="first")),
            "not json",
            json.dumps(event("log", run_id, message="second")),
            json.dumps(event("log", "another-run", message="elsewhere")),
            json.dumps(event("log", run_id, message="third")),
        )
        return CommandResult(exit_code=0)

    # Act
    run_repo_task(ctx, params_of(ctx), hub.tools(script))
    progress = hub.store.get(run_id)

    # Assert
    assert progress is not None
    assert [(log.source, log.message.split(":")[0]) for log in progress.logs] == [
        ("app", "first"),
        ("hub", "events line 2"),
        ("app", "second"),
        ("hub", "events line 4"),
        ("app", "third"),
    ]


@pytest.mark.parametrize(
    ("code", "error_code", "retryable"),
    [
        pytest.param(1, "repo_failed", False, id="unlisted"),
        pytest.param(3, "repo_busy", True, id="busy"),
        pytest.param(5, "repo_invalid_input", False, id="invalid-input"),
    ],
)
def test_run_repo_task_failing_exit_code_raises_by_its_outcome(
    hub: Harness, code: int, error_code: str, retryable: bool
) -> None:
    # Arrange
    ctx = hub.context()

    # Act
    with pytest.raises(RepoRunError) as caught:
        run_repo_task(ctx, params_of(ctx), hub.tools(exits(code, stderr="Traceback...\nValueError: no\n")))

    # Assert
    assert (caught.value.code, caught.value.retryable) == (error_code, retryable)
    assert str(caught.value).endswith(
        f"exited with code {code} ({error_code.removeprefix('repo_')}): Traceback...\nValueError: no"
    )
    progress = hub.store.get(ctx.run.run_id)
    assert progress is not None
    assert (progress.exit_code, progress.outcome) == (code, error_code.removeprefix("repo_"))


@pytest.mark.parametrize(
    ("stderr", "excerpt"),
    [
        pytest.param(
            "a" * 600 + "\n" + "b" * 300 + "\nValueError: no\n", "b" * 300 + "\nValueError: no", id="cut-line"
        ),
        pytest.param("a\n" + "b" * 500, "b" * 500, id="line-starts-at-the-limit"),
        pytest.param("a\n" + "b" * 501, "b" * 500, id="one-long-line"),
        pytest.param("é" * 100_000 + "\nlast\n", "last", id="over-the-read-limit"),
        pytest.param(" \n\n", "", id="blank"),
    ],
)
def test_run_repo_task_failing_quotes_stderr_from_a_line_start(hub: Harness, stderr: str, excerpt: str) -> None:
    # Arrange
    ctx = hub.context()

    # Act
    with pytest.raises(RepoRunError) as caught:
        run_repo_task(ctx, params_of(ctx), hub.tools(exits(9, stderr=stderr)))

    # Assert
    assert str(caught.value).partition("(failed)")[2] == (f": {excerpt}" if excerpt else "")


def test_run_repo_task_failing_without_stderr_names_the_code_alone(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()

    # Act / Assert
    with pytest.raises(RepoRunError, match=r"Tool-Repo make exited with code 9 \(failed\)$"):
        run_repo_task(ctx, params_of(ctx), hub.tools(exits(9)))


def test_run_repo_task_cancelled_exit_code_cancels_the_run(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()

    # Act / Assert
    with pytest.raises(TaskCancelledError, match="exited with code 4"):
        run_repo_task(ctx, params_of(ctx), hub.tools(exits(4)))


def test_run_repo_task_cancel_request_stops_the_command(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()

    def script(command: Command, watch: Watch) -> CommandResult:
        internals(hub.app).engine.store.request_cancel(ctx.run.run_id)
        return CommandResult(exit_code=1, stopped=watch())

    # Act
    with pytest.raises(TaskCancelledError, match="its command was stopped"):
        run_repo_task(ctx, params_of(ctx), hub.tools(script))

    # Assert
    progress = hub.store.get(ctx.run.run_id)
    assert progress is not None
    assert progress.outcome == "cancelled"


def test_run_repo_task_timeout_stops_the_command(hub: Harness) -> None:
    # Arrange: the deadline is 0 + 5; the first watch is at 10
    ctx = hub.context("hello", {})

    def script(command: Command, watch: Watch) -> CommandResult:
        return CommandResult(exit_code=1, stopped=watch())

    # Act
    with pytest.raises(RepoRunError, match="Stopped after the 5 s timeout"):
        run_repo_task(ctx, params_of(ctx), hub.tools(script, timeout=5, monotonic=Ticks(0, 10)))

    # Assert
    progress = hub.store.get(ctx.run.run_id)
    assert progress is not None
    assert progress.outcome == "failed"


def test_run_repo_task_exclusive_task_waits_for_the_repo_lock_until_cancelled(
    hub: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: another exclusive run holds the lock; the run is cancelled while it waits
    ctx = hub.context()
    held = FileLock(hub.tmp_path / "locks" / "Tool-Repo.lock")
    assert held.try_acquire()
    monkeypatch.setattr(time, "sleep", lambda _: internals(hub.app).engine.store.request_cancel(ctx.run.run_id))

    # Act
    try:
        with pytest.raises(TaskCancelledError):
            run_repo_task(ctx, params_of(ctx), hub.tools(exits(0)))
    finally:
        held.release()

    # Assert
    progress = hub.store.get(ctx.run.run_id)
    assert progress is not None
    assert [log.message for log in progress.logs] == [
        "Waiting for Tool-Repo's run lock: another exclusive task is running"
    ]


def test_run_repo_task_exclusive_task_wait_ends_at_the_timeout(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()
    held = FileLock(hub.tmp_path / "locks" / "Tool-Repo.lock")
    assert held.try_acquire()

    # Act / Assert
    try:
        with pytest.raises(TimeoutError, match="Still waiting for Tool-Repo's run lock"):
            run_repo_task(ctx, params_of(ctx), hub.tools(exits(0), timeout=1, monotonic=Ticks(0, 10)))
    finally:
        held.release()


def test_run_repo_task_releases_the_repo_lock(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()

    # Act
    run_repo_task(ctx, params_of(ctx), hub.tools(exits(0)))

    # Assert
    assert FileLock(hub.tmp_path / "locks" / "Tool-Repo.lock").try_acquire()


@pytest.mark.parametrize(
    ("params", "message"),
    [
        pytest.param({"task": "nope"}, "Tool-Repo has no task 'nope'", id="unknown-task"),
        pytest.param({"inputs": {"count": "x"}}, "count: 'x' is not of type 'integer'", id="wrong-type"),
        pytest.param({"inputs": {}}, "'count' is a required property", id="missing-required"),
        pytest.param({"inputs": {"count": 1, "zzz": 1}}, "make takes no input zzz", id="unknown-input"),
    ],
)
def test_run_repo_task_inputs_that_dont_fit_raise_invalid_input(
    hub: Harness, params: dict[str, Any], message: str
) -> None:
    # Arrange
    ctx = hub.context()
    request = params_of(ctx).model_copy(update=params)

    # Act / Assert
    with pytest.raises(RepoRunError, match=message) as caught:
        run_repo_task(ctx, request, hub.tools(exits(0)))
    assert caught.value.code == "repo_invalid_input"


@pytest.mark.parametrize(
    ("cwd", "code", "message"),
    [
        pytest.param("..", "repo_invalid_input", "outside the repository", id="outside"),
        pytest.param("missing", "repo_not_found", "doesn't exist", id="missing"),
    ],
)
def test_run_repo_task_unusable_working_folder_raises(hub: Harness, cwd: str, code: str, message: str) -> None:
    # Arrange
    ctx = hub.context()
    tools = hub.tools(exits(0))
    manifest = json.loads(json.dumps(tools.snapshot.manifest))
    manifest["invoke"]["cwd"] = cwd
    tools = dataclasses.replace(tools, snapshot=dataclasses.replace(tools.snapshot, manifest=manifest))

    # Act / Assert
    with pytest.raises(RepoRunError, match=message) as caught:
        run_repo_task(ctx, params_of(ctx), tools)
    assert caught.value.code == code


def test_run_repo_task_program_that_cant_start_raises_not_found(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()

    def script(command: Command, watch: Watch) -> CommandResult:
        raise FileNotFoundError("no such program")

    # Act / Assert
    with pytest.raises(RepoRunError, match=r"Couldn't start .*no such program") as caught:
        run_repo_task(ctx, params_of(ctx), hub.tools(script))
    assert caught.value.code == "repo_not_found"


@pytest.mark.parametrize(
    ("invoke", "code", "expected"),
    [
        pytest.param({}, 0, "succeeded", id="no-codes-zero"),
        pytest.param({}, 2, "failed", id="no-codes-other"),
        pytest.param({"exit_codes": {"0": "succeeded", "3": "busy"}}, 3, "busy", id="listed"),
        pytest.param({"exit_codes": {"0": "succeeded"}}, -9, "failed", id="unlisted"),
    ],
)
def test_outcome_of_maps_exit_codes(invoke: dict[str, Any], code: int, expected: str) -> None:
    assert outcome_of(invoke, code) == expected


# Progress that can't be recorded


@pytest.mark.parametrize(
    ("target", "error"),
    [
        pytest.param((RepoRunStore, "apply"), locked(), id="database"),
        pytest.param((EventReader, "read"), PermissionError("in use"), id="events-file"),
    ],
)
def test_run_repo_task_transient_progress_failure_records_every_event_once_in_order(
    hub: Harness,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    target: tuple[type, str],
    error: Exception,
) -> None:
    # Arrange: the second and third polls fail
    ctx = hub.context()
    run_id = ctx.run.run_id
    owner, method = target
    monkeypatch.setattr(owner, method, flaky(getattr(owner, method), lambda call: call in {2, 3}, error))

    def logged() -> list[str]:
        progress = hub.store.get(run_id)
        assert progress is not None
        return [log.message for log in progress.logs]

    def script(command: Command, watch: Watch) -> CommandResult:
        for number in range(1, 5):
            write_events(command, event("log", run_id, message=f"event {number}"))
            assert watch() is None
            seen.append(len(logged()))
        write_events(command, event("log", run_id, message="event 5"))
        return CommandResult(exit_code=0)

    seen: list[int] = []

    # Act
    result = run_repo_task(ctx, params_of(ctx), hub.tools(script))

    # Assert
    assert result["outcome"] == "succeeded"
    assert seen == [1, 1, 1, 4]
    assert logged() == [f"event {number}" for number in range(1, 6)]
    assert len([message for message in warnings(caplog) if str(error) in message]) == 1


@pytest.mark.parametrize(
    ("code", "error_code"), [pytest.param(0, None, id="succeeded"), pytest.param(3, "repo_busy", id="busy")]
)
def test_run_repo_task_persistent_database_failure_keeps_the_commands_outcome(
    hub: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, code: int, error_code: str | None
) -> None:
    # Arrange: once the attempt has started, nothing in the progress store works
    ctx = hub.context()
    for method in ("apply", "finish", "get"):
        monkeypatch.setattr(RepoRunStore, method, failing(locked()))

    def script(command: Command, watch: Watch) -> CommandResult:
        write_events(command, event("log", ctx.run.run_id, message="hi"))
        assert [watch(), watch(), watch()] == [None, None, None]
        return CommandResult(exit_code=code)

    # Act
    result, caught = None, None
    try:
        result = run_repo_task(ctx, params_of(ctx), hub.tools(script))
    except RepoRunError as exc:
        caught = exc.code

    # Assert
    assert caught == error_code
    if error_code is None:
        assert result is not None
        assert (result["outcome"], result["done"], result["total"]) == ("succeeded", None, None)
    messages = warnings(caplog)
    assert len([message for message in messages if "Couldn't record the run's progress" in message]) == 1
    assert len([message for message in messages if "1 progress entries were not recorded" in message]) == 1


def test_run_repo_task_failing_last_write_keeps_the_original_exception(
    hub: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    ctx = hub.context()
    monkeypatch.setattr(RepoRunStore, "apply", failing(locked()))

    def script(command: Command, watch: Watch) -> CommandResult:
        raise FileNotFoundError("no such program")

    # Act / Assert
    with pytest.raises(RepoRunError, match="no such program"):
        run_repo_task(ctx, params_of(ctx), hub.tools(script))


def test_run_repo_task_failing_cancel_check_is_repeated_on_the_next_poll(
    hub: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: progress can't be stored, and the first cancel check while the command runs fails
    ctx = hub.context()
    monkeypatch.setattr(RepoRunStore, "apply", failing(locked()))
    polls: list[str | None] = []

    def script(command: Command, watch: Watch) -> CommandResult:
        store = internals(hub.app).engine.store
        store.request_cancel(ctx.run.run_id)
        check = flaky(store.is_cancel_requested, lambda call: call == 1, locked())
        monkeypatch.setattr(store, "is_cancel_requested", check)
        polls.extend([watch(), watch()])
        return CommandResult(exit_code=1, stopped=polls[-1])

    # Act / Assert
    with pytest.raises(TaskCancelledError, match="its command was stopped"):
        run_repo_task(ctx, params_of(ctx), hub.tools(script))
    assert polls == [None, "cancelled"]


def test_run_repo_task_timeout_stops_the_command_when_the_database_fails(
    hub: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: the deadline is 0 + 5; the first watch is at 10
    ctx = hub.context("hello", {})
    for method in ("apply", "finish"):
        monkeypatch.setattr(RepoRunStore, method, failing(locked()))

    def script(command: Command, watch: Watch) -> CommandResult:
        monkeypatch.setattr(internals(hub.app).engine.store, "is_cancel_requested", failing(locked()))
        return CommandResult(exit_code=1, stopped=watch())

    # Act / Assert
    with pytest.raises(RepoRunError, match="Stopped after the 5 s timeout"):
        run_repo_task(ctx, params_of(ctx), hub.tools(script, timeout=5, monotonic=Ticks(0, 10)))


def test_run_repo_task_failing_wait_message_is_retried_while_waiting(
    hub: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: another run holds the lock for two polls; the first message about the wait can't be stored
    ctx = hub.context()
    held = FileLock(hub.tmp_path / "locks" / "Tool-Repo.lock")
    assert held.try_acquire()
    monkeypatch.setattr(RepoRunStore, "log", flaky(RepoRunStore.log, lambda call: call == 1, locked()))
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            held.release()

    monkeypatch.setattr(time, "sleep", sleep)

    # Act
    try:
        result = run_repo_task(ctx, params_of(ctx), hub.tools(exits(0)))
    finally:
        held.release()

    # Assert
    assert result["outcome"] == "succeeded"
    progress = hub.store.get(ctx.run.run_id)
    assert progress is not None
    assert [log.message for log in progress.logs] == [
        "Waiting for Tool-Repo's run lock: another exclusive task is running"
    ]


@pytest.mark.parametrize(
    ("method", "error"),
    [
        pytest.param("start", locked(), id="start-is-strict"),
        pytest.param("apply", ValueError("a bug"), id="unrelated-exception"),
    ],
)
def test_run_repo_task_other_store_failures_are_raised(
    hub: Harness, monkeypatch: pytest.MonkeyPatch, method: str, error: Exception
) -> None:
    # Arrange
    ctx = hub.context()
    monkeypatch.setattr(RepoRunStore, method, failing(error))

    # Act / Assert
    with pytest.raises(type(error), match=str(error)):
        run_repo_task(ctx, params_of(ctx), hub.tools(exits(0)))


# Reading events


def test_event_reader_reads_whole_lines_only_until_the_end(tmp_path: Path, hub: Harness) -> None:
    # Arrange
    path = tmp_path / "events.jsonl"
    reader = EventReader(path, "run-1", hub.app.repos.validator().event_problems)
    first = json.dumps(event("run.started", "run-1"))
    second = json.dumps(event("log", "run-1", message="hi"))

    # Act
    missing = reader.read()
    path.write_text(f"{first}\n\n{second[:10]}", encoding="utf-8")
    partial = reader.read()
    path.write_text(f"{first}\n\n{second}", encoding="utf-8")
    still_partial = reader.read()
    final = reader.read(final=True)

    # Assert
    assert (missing.events, missing.problems) == ([], [])
    assert [e["event"] for e in partial.events] == ["run.started"]
    assert still_partial.events == []
    assert [e["event"] for e in final.events] == ["log"]
    assert reader.line_number == 3


def test_event_reader_keeps_events_and_problems_in_file_order(tmp_path: Path, hub: Harness) -> None:
    # Arrange
    path = tmp_path / "events.jsonl"
    reader = EventReader(path, "run-1", hub.app.repos.validator().event_problems)
    lines = [
        json.dumps(event("run.started", "run-1")),
        "not json",
        json.dumps(event("log", "run-2", message="elsewhere")),
        json.dumps(event("log", "run-1", message="hi")),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Act
    batch = reader.read()

    # Assert
    assert [
        entry.message.split(":")[0] if isinstance(entry, EventProblem) else entry["event"] for entry in batch.entries
    ] == ["run.started", "events line 2", "events line 3", "log"]
    assert [e["event"] for e in batch.events] == ["run.started", "log"]
    assert len(batch.problems) == 2


# Progress store


def test_store_get_unknown_run_is_none(hub: Harness) -> None:
    assert hub.store.get("run-nope") is None


def test_store_start_again_clears_the_last_attempt(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()
    run_id = ctx.run.run_id
    store = hub.store
    store.start(run_id, attempt=1, repo="Tool-Repo", task="make", argv=["a"])
    store.apply(run_id, [event("item.started", run_id, item={"id": "i", "name": "I"}, message="one")])

    # Act
    store.start(run_id, attempt=2, repo="Tool-Repo", task="make", argv=["b"])
    progress = store.get(run_id)

    # Assert
    assert progress is not None
    assert (progress.attempt, progress.argv, progress.items, progress.logs) == (2, ["b"], [], [])
    assert progress.describe() == "no progress yet"


def test_store_records_errors_and_limits_logs(hub: Harness) -> None:
    # Arrange
    ctx = hub.context()
    run_id = ctx.run.run_id
    store = hub.store
    store.start(run_id, attempt=1, repo="Tool-Repo", task="make", argv=[])
    failed = {"id": "i", "name": "I", "status": "failed"}

    # Act
    store.apply(run_id, [])
    store.apply(
        run_id,
        [
            event("item.finished", run_id, item=failed, error={"message": "quota"}, progress={"done": 1, "total": 4}),
            event("run.finished", run_id, outcome="failed", error={"message": "gave up"}),
        ],
    )
    store.log(run_id, "info", "last")
    progress = store.get(run_id, log_limit=2)

    # Assert
    assert progress is not None
    assert progress.describe() == "1/4 done"
    assert [(i.status, i.started_at, i.error_message) for i in progress.items] == [("failed", None, "quota")]
    assert [(log.level, log.source, log.message) for log in progress.logs] == [
        ("error", "app", "gave up"),
        ("info", "hub", "last"),
    ]


# Timeouts and retries

SAFE = {"retry": {"safe": True}}


def set_make(hub: Harness, **fields: Any) -> None:
    """Declare `fields` on the repository's task `make`, and reload the catalog."""
    onboard_tool_repo(hub.tmp_path, **fields)
    hub.app.repos.reload()


def set_crashed_code(hub: Harness, **fields: Any) -> None:
    """set_make(), with exit code 2 meaning crashed."""
    set_make(hub, **fields)
    path = hub.root / "task-manifest.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["invoke"]["exit_codes"]["2"] = "crashed"
    path.write_text(json.dumps(document), encoding="utf-8")
    hub.app.repos.reload()


def times_out(command: Command, watch: Watch) -> CommandResult:
    """A command that does its work, then hangs until the run's timeout stops it."""
    reason = watch()
    assert reason == "timeout"
    return CommandResult(exit_code=1, stopped=reason)


def run_until_finished(hub: Harness, monkeypatch: pytest.MonkeyPatch, run: RunRecord, *scripts: Script) -> int:
    """Start the queued run as often as it's ready, attempt n with the nth script (then the last), its timeout already
    passed at the first check. Returns how often the command ran."""
    ran = 0

    def tools(ctx: TaskContext, repo: str) -> RepoRunTools:
        def script(command: Command, watch: Watch) -> CommandResult:
            nonlocal ran
            ran += 1
            return scripts[min(ran, len(scripts)) - 1](command, watch)

        return hub.tools(script, timeout=5, monotonic=Ticks(0, 1000))

    monkeypatch.setattr(declarations, "build_repo_run_tools", tools)
    while not hub.app.queue.get(run.run_id).finished:
        assert internals(hub.app).engine.store.next_ready() is not None, "the run waits instead of ending"
        tasks.run_here(hub.app, run.run_id)
    return ran


def queue_make(hub: Harness) -> RunRecord:
    return tasks.queue_repo_task(hub.app, "Tool-Repo", "make", {"count": 1}, ctx=CTX)


@pytest.fixture
def eager(tmp_path: Path) -> Harness:
    """A hub that retries at once, up to 3 attempts."""
    root = onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, max_attempts=3, retry_backoff_seconds=0)
    return Harness(app=app, root=root, tmp_path=tmp_path)


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({}, id="undeclared"),
        pytest.param({"retry": {"safe": False}}, id="declared-unsafe"),
        pytest.param({"timeout_seconds": 60}, id="own-timeout"),
    ],
)
@pytest.mark.parametrize(
    ("script", "error_code"),
    [
        pytest.param(times_out, "timeout", id="timeout"),
        pytest.param(exits(1), "repo_failed", id="failed"),
        pytest.param(exits(2), "repo_crashed", id="crashed"),
    ],
)
def test_a_task_not_declared_safe_such_as_an_upload_never_runs_twice(
    eager: Harness, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any], script: Script, error_code: str
) -> None:
    # Arrange
    set_crashed_code(eager, **fields)
    run = queue_make(eager)

    # Act
    ran = run_until_finished(eager, monkeypatch, run, script)

    # Assert
    record = eager.app.queue.get(run.run_id)
    assert ran == 1
    assert (record.status, record.error_code, record.attempt) == (RunStatus.FAILED, error_code, 1)


@pytest.mark.parametrize(
    ("retry", "attempts"),
    [
        pytest.param({"safe": True}, 3, id="hub-attempts"),
        pytest.param({"safe": True, "max_attempts": 2}, 2, id="fewer"),
        pytest.param({"safe": True, "max_attempts": 5}, 5, id="more"),
    ],
)
@pytest.mark.parametrize(
    "script",
    [pytest.param(times_out, id="timeout"), pytest.param(exits(1), id="failed"), pytest.param(exits(2), id="crashed")],
)
def test_a_safe_task_is_retried_up_to_its_attempts(
    eager: Harness, monkeypatch: pytest.MonkeyPatch, retry: dict[str, Any], attempts: int, script: Script
) -> None:
    # Arrange
    set_crashed_code(eager, retry=retry)
    run = queue_make(eager)

    # Act
    ran = run_until_finished(eager, monkeypatch, run, script)

    # Assert
    record = eager.app.queue.get(run.run_id)
    assert ran == attempts
    assert (record.status, record.attempt) == (RunStatus.FAILED, attempts)


@pytest.mark.parametrize(("code", "status"), [(5, RunStatus.FAILED), (4, RunStatus.CANCELLED)])
def test_a_safe_task_isnt_retried_after_invalid_input_or_a_cancel(
    eager: Harness, monkeypatch: pytest.MonkeyPatch, code: int, status: RunStatus
) -> None:
    # Arrange
    set_make(eager, **SAFE)
    run = queue_make(eager)

    # Act
    ran = run_until_finished(eager, monkeypatch, run, exits(code))

    # Assert
    assert (ran, eager.app.queue.get(run.run_id).status) == (1, status)


@pytest.mark.parametrize("fields", [{}, {"retry": {"safe": True, "max_attempts": 2}}], ids=["undeclared", "safe"])
def test_a_busy_task_is_retried_whatever_it_declares(
    eager: Harness, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    # Arrange
    set_make(eager, **fields)
    run = queue_make(eager)

    # Act
    ran = run_until_finished(eager, monkeypatch, run, exits(3))

    # Assert
    record = eager.app.queue.get(run.run_id)
    assert (ran, record.error_code, record.attempt) == (3, "repo_busy", 3)


def test_an_unsafe_task_that_fails_after_a_busy_attempt_isnt_run_again(
    eager: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    run = queue_make(eager)

    # Act
    ran = run_until_finished(eager, monkeypatch, run, exits(3), times_out)

    # Assert
    record = eager.app.queue.get(run.run_id)
    assert (ran, record.error_code, record.attempt) == (2, "timeout", 2)


def test_a_safe_task_waits_for_its_backoff_before_the_next_attempt(
    hub: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: the config waits 10 s before attempt 2
    set_make(hub, **SAFE)
    run = queue_make(hub)
    monkeypatch.setattr(declarations, "build_repo_run_tools", lambda _ctx, _repo: hub.tools(exits(1)))

    # Act
    tasks.run_here(hub.app, run.run_id)

    # Assert
    record = hub.app.queue.get(run.run_id)
    assert (record.status, record.error_code) == (RunStatus.QUEUED, "repo_failed")
    assert record.not_before is not None
    assert internals(hub.app).engine.store.next_ready() is None


def requeue_after(hub: Harness, outcome: str | None, *, error_code: str, message: str) -> RunRecord:
    """A run whose first attempt is over and which waits for the second, as an older ActionHub left it. `outcome` is
    the command's, None when it never started."""
    run = queue_make(hub)
    store = internals(hub.app).engine.store
    store.claim(run.run_id, worker_id="w-old", host="host")
    hub.store.start(run.run_id, attempt=1, repo="Tool-Repo", task="make", argv=["tool"])
    if outcome is not None:
        hub.store.finish(run.run_id, exit_code=1, outcome=outcome)
    store.requeue(run.run_id, delay_seconds=0, error_code=error_code, error_message=message)
    return run


def test_a_timed_out_run_an_older_version_requeued_isnt_run_again(
    eager: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    run = requeue_after(eager, "failed", error_code="timeout", message="Stopped after the 5 s timeout")

    # Act
    ran = run_until_finished(eager, monkeypatch, run, exits(0))

    # Assert: it fails with the error it already had
    record = eager.app.queue.get(run.run_id)
    assert (ran, record.status, record.error_code) == (0, RunStatus.FAILED, "timeout")
    assert record.error_message == (
        "Stopped after the 5 s timeout. Not run again: the task's manifest doesn't allow it (retry)"
    )


@pytest.mark.parametrize(
    ("fields", "outcome", "error_code"),
    [
        pytest.param({}, None, "timeout", id="waited-for-the-run-lock"),
        pytest.param({}, "busy", "repo_busy", id="busy"),
        pytest.param(SAFE, "failed", "timeout", id="declared-safe"),
    ],
)
def test_a_requeued_run_that_may_start_again_does(
    eager: Harness, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any], outcome: str | None, error_code: str
) -> None:
    # Arrange
    set_make(eager, **fields)
    run = requeue_after(eager, outcome, error_code=error_code, message="slow")

    # Act
    ran = run_until_finished(eager, monkeypatch, run, exits(0))

    # Assert
    assert (ran, eager.app.queue.get(run.run_id).status) == (1, RunStatus.SUCCEEDED)


@pytest.mark.parametrize("error", [TimeoutError("slow disk"), ConnectionResetError("share gone")])
@pytest.mark.parametrize(("fields", "retryable"), [({}, False), (SAFE, True)], ids=["undeclared", "safe"])
def test_run_repo_task_error_while_the_command_runs_follows_the_retry_rule(
    hub: Harness, error: Exception, fields: dict[str, Any], *, retryable: bool
) -> None:
    # Arrange
    set_make(hub, **fields)
    ctx = hub.context()

    def script(command: Command, watch: Watch) -> CommandResult:
        raise error

    # Act
    with pytest.raises(RepoRunError, match=str(error)) as caught:
        run_repo_task(ctx, params_of(ctx), hub.tools(script))

    # Assert
    assert caught.value.retryable is retryable


@pytest.mark.parametrize(
    ("fields", "default", "message"),
    [
        pytest.param({"timeout_seconds": 7}, 5, "7 s timeout (timeout_seconds in Tool-Repo's manifest)", id="own"),
        pytest.param({"timeout_seconds": 7}, 0, "7 s timeout (timeout_seconds in Tool-Repo's manifest)", id="only-own"),
        pytest.param({}, 5, "5 s timeout (tasks.timeout_seconds in ActionHub's config)", id="hub"),
    ],
)
def test_run_repo_task_timeout_says_which_limit_applied(
    hub: Harness, fields: dict[str, Any], default: float, message: str
) -> None:
    # Arrange
    set_make(hub, **fields)
    ctx = hub.context()

    # Act
    with pytest.raises(RepoRunError) as caught:
        run_repo_task(ctx, params_of(ctx), hub.tools(times_out, timeout=default, monotonic=Ticks(0, 100)))

    # Assert
    assert (caught.value.code, str(caught.value)) == ("timeout", f"Stopped after the {message}")


def test_run_repo_task_timeout_of_zero_overrides_the_hubs_limit(hub: Harness) -> None:
    # Arrange
    set_make(hub, timeout_seconds=0)
    ctx = hub.context()

    def script(command: Command, watch: Watch) -> CommandResult:
        assert watch() is None
        return CommandResult(exit_code=0)

    # Act
    result = run_repo_task(ctx, params_of(ctx), hub.tools(script, timeout=5, monotonic=Ticks(0, 100)))

    # Assert
    assert result["outcome"] == "succeeded"


def test_run_repo_task_timeout_starts_with_the_command_not_with_the_wait_for_the_lock(
    hub: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: 8 s pass before the lock is free, and 8 s more while the command runs, with a 10 s timeout
    now = 0.0
    set_make(hub, timeout_seconds=10)
    ctx = hub.context()
    held = FileLock(hub.tmp_path / "locks" / "Tool-Repo.lock")
    assert held.try_acquire()

    def sleep(seconds: float) -> None:
        nonlocal now
        now += 8
        held.release()

    monkeypatch.setattr(time, "sleep", sleep)

    def script(command: Command, watch: Watch) -> CommandResult:
        nonlocal now
        now += 8
        assert watch() is None
        return CommandResult(exit_code=0)

    # Act
    result = run_repo_task(ctx, params_of(ctx), hub.tools(script, monotonic=lambda: now))

    # Assert
    assert (now, result["outcome"]) == (16, "succeeded")


@pytest.mark.parametrize(
    ("task", "params", "scope", "is_repo", "title"),
    [
        ("repo-task", {"repo": "Tool-Repo", "task": "make"}, "", True, "Tool-Repo make"),
        ("repo-task", {}, "", True, "? ?"),
        ("greet", {}, "", False, "greet"),
        ("greet", {"repo": "Tool-Repo"}, "north", False, "greet north"),
    ],
)
def test_run_title_names_the_repository_task_or_the_apps_own(  # noqa: PLR0913, PLR0917 - one per column of the table
    hub: Harness, task: str, params: dict[str, Any], scope: str, is_repo: bool, title: str
) -> None:
    # Arrange
    run = dataclasses.replace(hub.context().run, task=task, params=params, scope=scope)

    # Act / Assert
    assert is_repo_task(run) is is_repo
    assert run_title(run) == title
