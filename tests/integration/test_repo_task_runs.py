"""Integration: repository tasks run for real. A worker starts the app's own run process, which runs the tool
repository's command line, records its progress events and maps its exit code; a cancel or the timeout stops the
command."""

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers.app import make_app
from helpers.repos import onboard_tool_repo
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import Dispatcher, RunStatus, SubprocessLauncher

pytestmark = pytest.mark.integration

CTX = LogContext.start("trk-repo-integration")
TIMEOUT = 60.0


def worker_for(app: tasks.App) -> Dispatcher:
    launcher = SubprocessLauncher(tasks.child_command(), env=tasks.child_environment(app.config))
    worker = Dispatcher(engine=app.engine, launcher=launcher, log=CTX)
    worker.start()
    return worker


def wait_until(condition: Callable[[], bool], worker: Dispatcher) -> None:
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        worker.tick()
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


def test_worker_runs_a_repo_task_and_records_its_progress(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, poll_seconds=0.05)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 3}, ctx=CTX, dry_run=True)
    worker = worker_for(app)

    # Act
    wait_until(lambda: app.queue.get(run.run_id).finished, worker)
    worker.stop()

    # Assert
    record = app.queue.get(run.run_id)
    progress = tasks.repo_progress(app, run.run_id)
    assert record.status is RunStatus.SUCCEEDED, record.error_message
    assert record.result == {
        "repo": "Tool-Repo",
        "task": "make",
        "exit_code": 0,
        "outcome": "succeeded",
        "done": 3,
        "total": 3,
    }
    assert progress is not None
    assert [item.status for item in progress.items] == ["succeeded"] * 3
    assert progress.argv[-1] == "--dry-run"
    assert [log.message for log in progress.logs] == ["dry_run=True"]
    assert (app.config.paths.output_dir / run.run_id / "events.jsonl").is_file()


def test_cancel_stops_a_running_repo_command(tmp_path: Path) -> None:
    # Arrange: the command would sleep for a minute
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, poll_seconds=0.05, cancel_grace_seconds=30)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1, "sleep": 60}, ctx=CTX)
    worker = worker_for(app)
    wait_until(lambda: (p := tasks.repo_progress(app, run.run_id)) is not None and p.done == 1, worker)
    started = time.monotonic()

    # Act
    app.queue.cancel(run.run_id, ctx=CTX)
    wait_until(lambda: app.queue.get(run.run_id).finished, worker)
    worker.stop()

    # Assert: stopped by the run itself, well before the cancel grace period
    record = app.queue.get(run.run_id)
    progress = tasks.repo_progress(app, run.run_id)
    assert record.status is RunStatus.CANCELLED
    assert time.monotonic() - started < 25
    assert progress is not None
    assert progress.outcome == "cancelled"


def test_timeout_stops_a_repo_command_and_fails_the_last_attempt(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, poll_seconds=0.05, timeout_seconds=1, max_attempts=1)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 0, "sleep": 60}, ctx=CTX)
    worker = worker_for(app)

    # Act
    wait_until(lambda: app.queue.get(run.run_id).finished, worker)
    worker.stop()

    # Assert
    record = app.queue.get(run.run_id)
    assert (record.status, record.error_code) == (RunStatus.FAILED, "timeout")
    assert record.error_message == "Stopped after the 1 s timeout"


def test_run_here_runs_a_prints_only_task_in_the_repository(tmp_path: Path) -> None:
    # Arrange
    root = onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "hello", ctx=CTX)

    # Act
    code = tasks.run_here(app, run.run_id)

    # Assert: it ran in the repository, without ActionHub's own settings
    record = app.queue.get(run.run_id)
    assert code == 0
    assert record.result is not None
    assert record.result["output"].strip() == f"hello from {root.resolve()}; APP_ENV=-"
