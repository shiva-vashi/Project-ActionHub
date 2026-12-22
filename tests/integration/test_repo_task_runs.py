"""Integration: repository tasks run for real. A worker starts the app's own run process, which runs the tool
repository's command line, records its progress events and maps its exit code; a cancel or the timeout stops the
command."""

import json
import os
import signal
import sys
import sysconfig
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers.app import make_app
from helpers.repos import onboard_tool_repo, repo_entry, tool_manifest, write_contract_dir, write_repo, write_tool_repo
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.core.pids_file import kill_recorded, recorded_pids
from project_action_hub.core.processes import process_identity
from project_action_hub.core.tasking import Dispatcher, RunStatus, SubprocessLauncher
from project_action_hub.core.tasking.locks import is_locked
from project_action_hub.tasks.app import internals

pytestmark = pytest.mark.integration

CTX = LogContext.start("trk-repo-integration")
TIMEOUT = 60.0
# Prints its environment, with text that cp1252 (Windows' default for redirected output) can't write.
REPORT_SCRIPT = """
import json, os
print(json.dumps({"text": "\u0915\u0948\u0932\u093e\u0936 \u2713", "env": dict(os.environ)}, ensure_ascii=False))
"""
# Uploads, which must happen once, then hangs.
UPLOAD_SCRIPT = """
import time
with open("uploads.txt", "a") as uploads:
    print("uploaded", file=uploads)
time.sleep(60)
"""


def worker_for(app: tasks.App) -> Dispatcher:
    launcher = SubprocessLauncher(tasks.child_command(), env=tasks.child_environment(app.config))
    worker = Dispatcher(engine=internals(app).engine, launcher=launcher, log=CTX)
    worker.start()
    return worker


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.05)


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


def test_a_busy_repository_doesnt_hold_up_another_repository(tmp_path: Path) -> None:
    # Arrange: on two slots, a long run of Busy-Repo, a second one behind it, then a run of Other-Repo
    names = ("Busy-Repo", "Other-Repo")
    write_contract_dir(
        tmp_path / "contract", [repo_entry(write_tool_repo(tmp_path / "repos" / name, name), name) for name in names]
    )
    app = make_app(tmp_path, poll_seconds=0.05, max_concurrent=2)
    long = tasks.queue_repo_task(app, "Busy-Repo", "make", {"count": 1, "sleep": 60}, ctx=CTX)
    waiting = tasks.queue_repo_task(app, "Busy-Repo", "make", {"count": 1}, ctx=CTX)
    other = tasks.queue_repo_task(app, "Other-Repo", "make", {"count": 1}, ctx=CTX)
    worker = worker_for(app)

    # Act
    wait_until(lambda: app.queue.get(other.run_id).finished, worker)
    meanwhile = [app.queue.get(run.run_id).status for run in (long, waiting, other)]
    app.queue.cancel(long.run_id, ctx=CTX)
    wait_until(lambda: app.queue.get(waiting.run_id).finished, worker)
    worker.stop()

    # Assert
    assert meanwhile == [RunStatus.RUNNING, RunStatus.QUEUED, RunStatus.SUCCEEDED]
    assert app.queue.get(long.run_id).status is RunStatus.CANCELLED
    assert app.queue.get(waiting.run_id).status is RunStatus.SUCCEEDED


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


def test_an_upload_stopped_by_its_own_timeout_isnt_run_again(tmp_path: Path) -> None:
    # Arrange: the command uploads, then hangs; attempts are left and there's no backoff
    root = onboard_tool_repo(tmp_path, timeout_seconds=2)
    (root / "tool.py").write_text(UPLOAD_SCRIPT, encoding="utf-8")
    app = make_app(tmp_path, poll_seconds=0.05, max_attempts=3, retry_backoff_seconds=0)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 0}, ctx=CTX)
    worker = worker_for(app)

    # Act
    wait_until(lambda: app.queue.get(run.run_id).finished, worker)
    worker.stop()

    # Assert
    record = app.queue.get(run.run_id)
    assert (record.status, record.error_code, record.attempt) == (RunStatus.FAILED, "timeout", 1)
    assert record.error_message == "Stopped after the 2 s timeout (timeout_seconds in Tool-Repo's manifest)"
    assert (root / "uploads.txt").read_text(encoding="utf-8") == "uploaded\n"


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


def test_a_command_gets_no_trace_of_the_hubs_venv_and_writes_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: the environment `uv run` gives ActionHub
    root = onboard_tool_repo(tmp_path)
    (root / "tool.py").write_text(REPORT_SCRIPT, encoding="utf-8")
    scripts = sysconfig.get_path("scripts")
    monkeypatch.setenv("VIRTUAL_ENV", sys.prefix)
    monkeypatch.setenv("PATH", os.pathsep.join([scripts, str(tmp_path)]))
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    app = make_app(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "hello", ctx=CTX)

    # Act
    code = tasks.run_here(app, run.run_id)

    # Assert
    record = app.queue.get(run.run_id)
    assert code == 0, record.error_message
    assert record.result is not None
    report = json.loads(record.result["output"])
    assert report["text"] == "\u0915\u0948\u0932\u093e\u0936 \u2713"
    assert "VIRTUAL_ENV" not in report["env"]
    assert report["env"]["PATH"] == str(tmp_path)
    assert report["env"]["PYTHONIOENCODING"] == "utf-8"


def test_a_run_uses_the_manifest_copy_saved_at_reload_not_the_live_manifest(tmp_path: Path) -> None:
    # Arrange: queue a run, then change the repository's manifest so `make` would only say hello
    root = onboard_tool_repo(tmp_path)
    app = make_app(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 2}, ctx=CTX)
    changed = tool_manifest()
    changed["tasks"][0]["argv"] = ["hello"]
    write_repo(root, changed)

    # Act
    code = tasks.run_here(app, run.run_id)

    # Assert: the copy's argv ran, so the items were made
    progress = tasks.repo_progress(app, run.run_id)
    assert code == 0
    assert progress is not None
    assert progress.argv[-2:] == ["make", "2"]
    assert [item.item_id for item in progress.items] == ["item-0", "item-1"]


def test_a_busy_exit_is_retried_and_the_next_attempt_starts_its_progress_afresh(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, max_attempts=2, retry_backoff_seconds=0)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1, "busy_once": True}, ctx=CTX)

    # Act
    tasks.run_here(app, run.run_id)
    after_busy = app.queue.get(run.run_id)
    busy_progress = tasks.repo_progress(app, run.run_id)
    tasks.run_here(app, run.run_id)

    # Assert: the busy attempt went back to the queue, and the second one replaced its progress
    record = app.queue.get(run.run_id)
    progress = tasks.repo_progress(app, run.run_id)
    assert (after_busy.status, after_busy.error_code, after_busy.attempt) == (RunStatus.QUEUED, "repo_busy", 1)
    assert busy_progress is not None
    assert [item.item_id for item in busy_progress.items] == ["waiting"]
    assert (record.status, record.attempt) == (RunStatus.SUCCEEDED, 2)
    assert progress is not None
    assert (progress.attempt, progress.outcome) == (2, "succeeded")
    assert [item.item_id for item in progress.items] == ["item-0"]
    assert all("busy" not in line.message for line in progress.logs)


def test_a_command_that_outlived_its_worker_and_run_process_is_killed_before_the_next_one_starts(
    tmp_path: Path,
) -> None:
    # Arrange: a run's process runs a repository's command for a worker that is gone, then dies too
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, poll_seconds=0.05)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1, "sleep": 60}, ctx=CTX)
    after = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=CTX)
    internals(app).engine.store.claim(run.run_id, worker_id="w-dead", host="h")
    pids_file = internals(app).engine.locks.run_pids_path(run.run_id)
    launcher = SubprocessLauncher(tasks.child_command(), env=tasks.child_environment(app.config))
    process = launcher.launch(app.queue.get(run.run_id))
    try:
        until(lambda: bool(recorded_pids(pids_file)))
        command = recorded_pids(pids_file)[0]
        run_pid = app.queue.get(run.run_id).pid
        assert run_pid is not None
        tasks.record_dead_runs(app, CTX)
        while_its_process_lives = app.queue.get(run.run_id).status
        os.kill(run_pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        until(
            lambda: process.poll() is not None and not is_locked(internals(app).engine.locks.run_lock_path(run.run_id))
        )
        outlived = process_identity(command) is not None

        # Act: what the web UI does when a page is read
        tasks.record_dead_runs(app, CTX)

        # Assert
        assert while_its_process_lives is RunStatus.RUNNING
        assert outlived
        with pytest.raises(ProcessLookupError):
            process_identity(command)
        assert app.queue.get(run.run_id).error_code == "abandoned"
        assert not pids_file.exists()
        assert internals(app).engine.store.claim(after.run_id, worker_id="w-new", host="h") is not None
    finally:
        process.kill()
        kill_recorded(pids_file)
