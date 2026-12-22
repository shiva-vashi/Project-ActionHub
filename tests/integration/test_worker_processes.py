"""Integration: real processes. OS locks die with their process, the worker keeps to the slots across run
processes, a run process that dies is recorded and frees its slot, and a program a killed run process recorded can
still be killed."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from helpers.alerts import DISCORD_URL, FakeSender
from helpers.config import base_config, write_config_dir
from helpers.engine import build_registry
from project_action_hub.core.config import load_config
from project_action_hub.core.logging import LogContext
from project_action_hub.core.processes import KillReport, kill_recorded
from project_action_hub.core.tasking import (
    AlertOutbox,
    Dispatcher,
    Engine,
    RunStatus,
    SubprocessLauncher,
    TaskQueue,
    open_engine,
    reconcile_orphans,
)
from project_action_hub.core.tasking.locks import is_locked
from project_action_hub.ops.alerts import AlertDelivery

pytestmark = pytest.mark.integration

RUN_CHILD = Path(__file__).resolve().parents[1] / "helpers" / "run_child.py"
TIMEOUT = 60.0


def real_engine(tmp_path: Path, **tasks_settings: object) -> tuple[Engine, Path]:
    base = base_config()
    base["tasks"].update(tasks_settings)
    folder = write_config_dir(tmp_path, base=base)
    return open_engine(load_config(config_dir=folder, environ={}), build_registry()), folder


def wait_for(condition: object, worker: Dispatcher | None = None) -> None:
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        if worker is not None:
            worker.tick()
        if callable(condition) and condition():
            return
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


def test_file_lock_is_released_when_its_process_is_killed(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "held.lock"
    script = (
        "import sys, time; from pathlib import Path; from project_action_hub.core.tasking.locks import FileLock; "
        f"lock = FileLock(Path(r'{path}')); assert lock.try_acquire(); print('held', flush=True); time.sleep(60)"
    )
    child = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)  # noqa: S603
    assert child.stdout is not None
    assert child.stdout.readline().strip() == "held"

    # Act
    held_while_alive = is_locked(path)
    child.kill()
    child.wait(TIMEOUT)
    child.stdout.close()

    # Assert: Windows releases a dead process's locks asynchronously (milliseconds), so allow a moment
    assert held_while_alive
    wait_for(lambda: not is_locked(path))


def test_kill_recorded_kills_the_program_of_a_killed_run_process(tmp_path: Path) -> None:
    # Arrange: a run process runs a program that holds a lock and sleeps, keeping its pid in the pids file
    lock_path, pid_file = tmp_path / "program.lock", tmp_path / "run.pids"
    program = (
        "import time; from pathlib import Path; from project_action_hub.core.tasking.locks import FileLock; "
        f"assert FileLock(Path(r'{lock_path}')).try_acquire(); time.sleep(60)"
    )
    run_process = (
        "import os, sys; from pathlib import Path; "
        "from project_action_hub.services.commands import Command, ProcessRunner; "
        f"folder = Path(r'{tmp_path}'); "
        f"command = Command([sys.executable, '-c', {program!r}], folder, dict(os.environ), "
        f"folder / 'out.txt', folder / 'err.txt', pid_file=Path(r'{pid_file}')); "
        "ProcessRunner(0.05).run(command, lambda: None)"
    )
    child = subprocess.Popen([sys.executable, "-c", run_process])  # noqa: S603
    try:
        wait_for(lambda: is_locked(lock_path))
        child.kill()  # as the worker kills a run's process: it can't stop its program
        child.wait(TIMEOUT)
        left_running = is_locked(lock_path) and pid_file.exists()

        # Act
        killed = kill_recorded(pid_file)

        # Assert
        assert left_running
        assert len(killed.killed) == 1
        assert not pid_file.exists()
        wait_for(lambda: not is_locked(lock_path))
    finally:
        child.kill()
        kill_recorded(pid_file)


def test_kill_recorded_leaves_a_real_process_that_reused_the_id(tmp_path: Path) -> None:
    # Arrange: a harmless process has the ID of a recorded program that was created at another time
    path = tmp_path / "run.pids"
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    path.write_text(f"{child.pid} win:1\n", encoding="utf-8")

    # Act
    report = kill_recorded(path)
    still_running = child.poll() is None
    child.communicate(b"\n")

    # Assert
    assert report == KillReport()
    assert still_running
    assert child.returncode == 0


def test_worker_runs_processes_one_at_a_time_and_writes_run_logs(tmp_path: Path) -> None:
    # Arrange
    engine, folder = real_engine(tmp_path, max_concurrent=1, poll_seconds=0.05)
    queue = TaskQueue(engine)
    ctx = LogContext.start("trk-integration")
    runs = [queue.submit("wait", {"seconds": 0.3}, ctx=ctx) for _ in range(2)]
    worker = Dispatcher(engine, SubprocessLauncher([sys.executable, str(RUN_CHILD), str(folder)]), ctx)
    worker.start()

    # Act
    wait_for(lambda: all(engine.store.get(r.run_id).finished for r in runs), worker)
    worker.stop()

    # Assert
    first, second = (engine.store.get(r.run_id) for r in runs)
    assert (first.status, second.status) == (RunStatus.SUCCEEDED, RunStatus.SUCCEEDED)
    assert first.finished_at is not None
    assert second.started_at is not None
    assert second.started_at >= first.finished_at  # never both at once
    log_text = (engine.config.paths.logs_dir / f"{first.run_id}.log").read_text(encoding="utf-8")
    assert "trk-integration" in log_text
    assert (engine.config.paths.logs_dir / f"{first.run_id}-events.jsonl").stat().st_size > 0


def test_worker_records_a_crashed_run_process_and_frees_its_slot(tmp_path: Path) -> None:
    # Arrange
    engine, folder = real_engine(tmp_path, max_concurrent=1, poll_seconds=0.05)
    queue = TaskQueue(engine)
    ctx = LogContext.start("trk-crash")
    crashed = queue.submit("crash", ctx=ctx)
    after = queue.submit("echo", {"text": "next"}, ctx=ctx)
    worker = Dispatcher(engine, SubprocessLauncher([sys.executable, str(RUN_CHILD), str(folder)]), ctx)
    worker.start()

    # Act
    wait_for(lambda: engine.store.get(after.run_id).finished, worker)
    worker.stop()

    # Assert
    record = engine.store.get(crashed.run_id)
    assert (record.status, record.error_code, record.exit_code) == (RunStatus.FAILED, "abandoned", 7)
    assert engine.store.get(after.run_id).status is RunStatus.SUCCEEDED


def test_run_of_a_killed_worker_is_abandoned_once_its_process_is_gone_too(tmp_path: Path) -> None:
    # Arrange: a real worker process runs a long task in its own process
    engine, folder = real_engine(tmp_path, max_concurrent=1, poll_seconds=0.05)
    ctx = LogContext.start("trk-killed")
    run = TaskQueue(engine).submit("wait", {"seconds": 60}, ctx=ctx)
    script = (
        "import sys, threading; sys.path.insert(0, sys.argv[1]); from pathlib import Path; "
        "from helpers.engine import build_registry; from project_action_hub.core.config import load_config; "
        "from project_action_hub.core.logging import LogContext; "
        "from project_action_hub.core.tasking import Dispatcher, SubprocessLauncher, open_engine; "
        "engine = open_engine(load_config(config_dir=Path(sys.argv[3]), environ={}), build_registry()); "
        "launcher = SubprocessLauncher([sys.executable, sys.argv[2], sys.argv[3]]); "
        "Dispatcher(engine, launcher, LogContext.start()).run_forever(threading.Event())"
    )
    tests_dir = RUN_CHILD.parents[1]
    worker = subprocess.Popen([sys.executable, "-c", script, str(tests_dir), str(RUN_CHILD), str(folder)])  # noqa: S603
    pid = None
    try:
        wait_for(lambda: engine.store.get(run.run_id).pid is not None)
        pid = engine.store.get(run.run_id).pid
        workers_before = engine.locks.live_workers()

        # Act: the worker is killed, then the run's process
        worker.kill()
        worker.wait(TIMEOUT)
        wait_for(lambda: engine.locks.live_workers() == 0)
        reconcile_orphans(engine, ctx, starting_seconds=30)
        while_process_lives = engine.store.get(run.run_id).status
        assert pid is not None
        os.kill(pid, signal.SIGTERM)
        wait_for(lambda: not is_locked(engine.locks.run_lock_path(run.run_id)))
        reconcile_orphans(engine, ctx, starting_seconds=30)
    finally:
        worker.kill()

    # Assert
    record = engine.store.get(run.run_id)
    assert (workers_before, while_process_lives) == (1, RunStatus.RUNNING)
    assert (record.status, record.error_code) == (RunStatus.FAILED, "abandoned")


def test_worker_sends_one_alert_for_each_failed_or_crashed_run_process(tmp_path: Path) -> None:
    # Arrange: the run processes read the alert settings from the config files, and only the sender is a fake
    files: dict[str, object] = {
        "config.local.json": {"alerts": {"discord": {"enabled": True}}},
        "secrets.json": {"alerts": {"discord": {"webhook_url": DISCORD_URL}}},
    }
    base = base_config()
    base["tasks"]["poll_seconds"] = 0.05
    folder = write_config_dir(tmp_path, files, base=base)
    engine = open_engine(load_config(config_dir=folder, environ={}), build_registry())
    ctx = LogContext.start("trk-alerts")
    queue = TaskQueue(engine)
    failed, crashed = queue.submit("fail", ctx=ctx), queue.submit("crash", ctx=ctx)
    last = queue.submit("echo", {"text": "no alert"}, ctx=ctx)
    sender = FakeSender()
    outbox = AlertOutbox(engine.store.path, engine.clock)
    settings = engine.config.settings.alerts
    alerts = AlertDelivery(outbox=outbox, settings=settings, sender=sender, title_of=lambda run: run.task, log=ctx)
    launcher = SubprocessLauncher([sys.executable, str(RUN_CHILD), str(folder)])
    worker = Dispatcher(engine, launcher, ctx, on_tick=(alerts.tick,))
    worker.start()

    # Act
    wait_for(lambda: queue.get(last.run_id).finished and len(sender.posts) >= 2, worker)
    worker.tick()
    worker.stop()
    alerts.stop(TIMEOUT)

    # Assert
    texts = [message["embeds"][0]["description"] for _, message in sender.posts]
    assert len(texts) == 2
    assert failed.run_id in texts[0]
    assert crashed.run_id in texts[1]
