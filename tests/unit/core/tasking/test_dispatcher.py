"""Tests for the Dispatcher with a fake launcher: start order, slots, rate limit, timeouts, cancels, dead processes,
orphans of stopped workers, and housekeeping."""

import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from helpers.app import make_app
from helpers.clock import FakeClock
from helpers.engine import claim, make_engine, submit
from helpers.repos import onboard_tool_repo
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.core.pids_file import KillReport
from project_action_hub.core.tasking import (
    Dispatcher,
    Engine,
    RunRecord,
    RunStatus,
    SubprocessLauncher,
    execute_run,
    reconcile_orphans,
)
from project_action_hub.core.tasking.housekeeping import remove_older
from project_action_hub.core.tasking.locks import FileLock
from project_action_hub.tasks.app import internals


@dataclass
class FakeProcess:
    pid: int = 4242
    code: int | None = None
    on_kill: int | None = -15
    killed: bool = False

    def poll(self) -> int | None:
        return self.code

    def kill(self) -> None:
        self.killed = True
        self.code = self.on_kill


@dataclass
class FakeLauncher:
    """`execute`: run the attempt in this process at once; `hang`: never finish until killed; `die`: exit 9
    without recording anything; `error`: raise `failure` instead of starting."""

    engine: Engine
    mode: str = "execute"
    failure: Exception = field(default_factory=lambda: OSError("no such program"))
    launched: list[str] = field(default_factory=list)
    processes: dict[str, FakeProcess] = field(default_factory=dict)

    def launch(self, run: RunRecord) -> FakeProcess:
        if self.mode == "error":
            raise self.failure
        self.launched.append(run.run_id)
        process = FakeProcess()
        if self.mode == "execute":
            process.code = execute_run(self.engine, run.run_id)
        elif self.mode == "die":
            process.code = 9
        self.processes[run.run_id] = process
        return process


@dataclass
class Killer:
    """Stands in for kill_recorded: notes which run's pids file it got, and the run's status at that moment."""

    engine: Engine
    report: KillReport = field(default_factory=KillReport)
    error: OSError | None = None
    calls: list[tuple[str, RunStatus | None]] = field(default_factory=list)

    def __call__(self, path: Path, *, just_stopped: bool) -> KillReport:
        assert not just_stopped
        known = self.engine.store.stored([path.stem])
        self.calls.append((path.stem, self.engine.store.get(path.stem).status if known else None))
        if self.error:
            raise self.error
        path.unlink(missing_ok=True)
        return self.report


def dispatcher(engine: Engine, launcher: FakeLauncher, clock: FakeClock, worker_id: str = "w-test") -> Dispatcher:
    return Dispatcher(
        engine=engine,
        launcher=launcher,
        log=LogContext.start("trk-worker"),
        worker_id=worker_id,
        host="host",
        monotonic=clock.seconds,
    )


def test_tick_starts_runs_by_priority_within_the_slots(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=2)
    launcher = FakeLauncher(engine, mode="hang")
    low = submit(engine, "echo", {"text": "low"}, priority=0)
    high = submit(engine, "echo", {"text": "high"}, priority=5)
    third = submit(engine, "echo", {"text": "third"}, priority=0)
    worker = dispatcher(engine, launcher, clock)
    worker.start()

    # Act
    worker.tick()

    # Assert
    assert launcher.launched == [high.run_id, low.run_id]
    assert engine.store.get(third.run_id).status is RunStatus.QUEUED
    assert engine.store.get(high.run_id).worker_id == "w-test"
    worker.stop()


def test_tick_finished_children_free_their_slot_for_the_next_run(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=1)
    launcher = FakeLauncher(engine)
    first = submit(engine, "echo", {"text": "a"})
    second = submit(engine, "echo", {"text": "b"})
    worker = dispatcher(engine, launcher, clock)

    # Act
    worker.tick()  # starts first (it finishes at once)
    worker.tick()  # reaps it, starts second

    # Assert
    assert launcher.launched == [first.run_id, second.run_id]
    assert engine.store.get(first.run_id).status is RunStatus.SUCCEEDED


def test_tick_exclusive_run_blocks_the_runs_behind_it(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=2)
    launcher = FakeLauncher(engine, mode="hang")
    first = submit(engine, "echo", {"text": "a"}, priority=9)
    big = submit(engine, "big", priority=5)
    submit(engine, "echo", {"text": "after"}, priority=0)
    worker = dispatcher(engine, launcher, clock)

    # Act
    worker.tick()

    # Assert: one slot is free, but the exclusive run needs both, so the small run behind it waits too
    assert launcher.launched == [first.run_id]
    launcher.processes[first.run_id].code = 0
    engine.store.finish(first.run_id, RunStatus.SUCCEEDED)
    worker.tick()
    assert launcher.launched == [first.run_id, big.run_id]


def test_tick_runs_waiting_for_a_lock_key_take_no_slot_and_are_passed(tmp_path: Path) -> None:
    # Arrange: three runs of one key, then a run of another, on two slots
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=2)
    launcher = FakeLauncher(engine, mode="hang")
    first, second, third = (submit(engine, "echo", {"text": "a"}, lock_key="a", priority=5) for _ in range(3))
    other = submit(engine, "echo", {"text": "b"}, lock_key="b")
    worker = dispatcher(engine, launcher, clock)

    # Act
    worker.tick()

    # Assert: the next run of the key starts only when the first has ended
    assert launcher.launched == [first.run_id, other.run_id]
    engine.store.finish(first.run_id, RunStatus.SUCCEEDED)
    launcher.processes[first.run_id].code = 0
    worker.tick()
    assert launcher.launched == [first.run_id, other.run_id, second.run_id]
    assert engine.store.get(third.run_id).status is RunStatus.QUEUED


def test_tick_exclusive_run_behind_a_blocked_lock_key_still_isnt_starved(tmp_path: Path) -> None:
    # Arrange: `big` needs both slots; the run of the held key ahead of it is passed, the small run behind it waits
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=2)
    launcher = FakeLauncher(engine, mode="hang")
    holder = submit(engine, "echo", {"text": "a"}, lock_key="a", priority=9)
    blocked = submit(engine, "echo", {"text": "a"}, lock_key="a", priority=4)
    big = submit(engine, "big", priority=5)
    submit(engine, "echo", {"text": "after"}, priority=0)
    worker = dispatcher(engine, launcher, clock)

    # Act
    worker.tick()

    # Assert
    assert launcher.launched == [holder.run_id]
    engine.store.finish(holder.run_id, RunStatus.SUCCEEDED)
    launcher.processes[holder.run_id].code = 0
    worker.tick()
    assert launcher.launched == [holder.run_id, big.run_id]
    assert engine.store.get(blocked.run_id).status is RunStatus.QUEUED


def test_two_workers_never_run_one_lock_key_twice(tmp_path: Path) -> None:
    # Arrange: free slots for both runs, and both workers looking at the same time
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=4)
    runs = [submit(engine, "echo", {"text": "a"}, lock_key="a") for _ in range(2)]
    launchers = [FakeLauncher(engine, mode="hang") for _ in range(2)]
    workers = [dispatcher(engine, launcher, clock, f"w-{n}") for n, launcher in enumerate(launchers)]
    for worker in workers:
        worker.start()
    start = threading.Barrier(2)

    def tick(worker: Dispatcher) -> None:
        start.wait()
        worker.tick()

    threads = [threading.Thread(target=tick, args=(worker,)) for worker in workers]

    # Act
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for worker in workers:
        worker.stop()

    # Assert
    assert launchers[0].launched + launchers[1].launched == [runs[0].run_id]
    assert engine.store.get(runs[1].run_id).status is RunStatus.QUEUED


@pytest.mark.parametrize("alive", [True, False], ids=["live_orphan", "dead_orphan"])
def test_tick_an_orphan_holds_its_lock_key_while_its_process_lives(tmp_path: Path, alive: bool) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=2)
    orphan = claim(engine, submit(engine, "echo", {"text": "a"}, lock_key="a"), worker_id="w-dead")
    run_lock = FileLock(engine.locks.run_lock_path(orphan.run_id))
    if alive:
        run_lock.try_acquire()
    waiting = submit(engine, "echo", {"text": "b"}, lock_key="a")
    launcher = FakeLauncher(engine, mode="hang")

    # Act
    dispatcher(engine, launcher, clock).tick()
    run_lock.release()

    # Assert
    assert launcher.launched == ([] if alive else [waiting.run_id])


def test_tick_lock_disabled_starts_every_ready_run(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, lock_enabled=False, max_concurrent=1)
    launcher = FakeLauncher(engine, mode="hang")
    for text in "abc":
        submit(engine, "echo", {"text": text})

    # Act
    dispatcher(engine, launcher, clock).tick()

    # Assert
    assert len(launcher.launched) == 3


def test_tick_rate_limit_caps_starts_per_minute(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, rate_limit_per_minute=2, lock_enabled=False)
    launcher = FakeLauncher(engine)
    for text in "abc":
        submit(engine, "echo", {"text": text})
    worker = dispatcher(engine, launcher, clock)

    # Act
    worker.tick()
    started_first_minute = len(launcher.launched)
    clock.advance(61)
    worker.tick()

    # Assert
    assert (started_first_minute, len(launcher.launched)) == (2, 3)


def test_tick_process_exiting_without_a_result_is_abandoned(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    run = submit(engine, "echo", {"text": "a"})
    worker = dispatcher(engine, FakeLauncher(engine, mode="die"), clock)

    # Act
    worker.tick()
    worker.tick()

    # Assert
    record = engine.store.get(run.run_id)
    assert (record.status, record.error_code, record.exit_code) == (RunStatus.FAILED, "abandoned", 9)
    assert engine.locks.slots.free() == 1


def test_tick_launch_error_fails_the_run_and_frees_the_slot(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    run = submit(engine, "echo", {"text": "a"})

    # Act
    dispatcher(engine, FakeLauncher(engine, mode="error"), clock).tick()

    # Assert
    record = engine.store.get(run.run_id)
    assert (record.status, record.error_code) == (RunStatus.FAILED, "dependency_missing")
    assert engine.locks.slots.free() == 1


def test_tick_unexpected_launch_error_fails_the_run_and_the_worker_goes_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=1)
    broken = submit(engine, "echo", {"text": "a"})
    launcher = FakeLauncher(engine, mode="error", failure=RuntimeError("broken launcher"))
    worker = dispatcher(engine, launcher, clock)

    # Act
    with caplog.at_level(logging.ERROR):
        worker.tick()
    free = engine.locks.slots.free()
    launcher.mode = "execute"
    following = submit(engine, "echo", {"text": "b"})
    worker.tick()

    # Assert
    record = engine.store.get(broken.run_id)
    assert (record.status, record.error_code) == (RunStatus.FAILED, "unknown")
    assert record.error_message == "Couldn't start the run's process: RuntimeError: broken launcher"
    assert free == 1
    errors = [event.getMessage() for event in caplog.records if event.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "echo: couldn't start its process" in errors[0]
    assert "RuntimeError" in errors[0]
    assert engine.store.get(following.run_id).status is RunStatus.SUCCEEDED


def test_tick_timeout_stops_the_process_and_retries_then_fails(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, timeout_seconds=60, max_attempts=2, retry_backoff_seconds=5)
    launcher = FakeLauncher(engine, mode="hang")
    run = submit(engine, "echo", {"text": "a"})
    worker = dispatcher(engine, launcher, clock)

    # Act: attempt 1 times out and is queued again
    worker.tick()
    clock.advance(61)
    worker.tick()  # kills
    worker.tick()  # reaps
    after_first = engine.store.get(run.run_id)
    clock.advance(5)
    worker.tick()  # attempt 2 starts
    clock.advance(61)
    worker.tick()
    worker.tick()

    # Assert
    assert (after_first.status, after_first.error_code) == (RunStatus.QUEUED, "timeout")
    final = engine.store.get(run.run_id)
    assert (final.status, final.error_code, final.attempt) == (RunStatus.FAILED, "timeout", 2)
    assert all(p.killed for p in launcher.processes.values())


def test_tick_task_timeout_overrides_the_setting(tmp_path: Path) -> None:
    # Arrange: the "wait" task sets timeout_seconds=30; the setting says no limit
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, timeout_seconds=0, max_attempts=1)
    launcher = FakeLauncher(engine, mode="hang")
    run = submit(engine, "wait")
    worker = dispatcher(engine, launcher, clock)

    # Act
    worker.tick()
    clock.advance(31)
    worker.tick()

    # Assert
    assert launcher.processes[run.run_id].killed


def test_tick_cancel_requested_stops_the_process_after_the_grace_period(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, cancel_grace_seconds=10)
    launcher = FakeLauncher(engine, mode="hang")
    run = submit(engine, "echo", {"text": "a"})
    worker = dispatcher(engine, launcher, clock)
    worker.tick()
    engine.store.request_cancel(run.run_id)

    # Act
    worker.tick()  # sees the request: grace starts
    terminated_early = launcher.processes[run.run_id].killed
    clock.advance(10)
    worker.tick()  # grace over: kills
    worker.tick()  # reaps

    # Assert
    record = engine.store.get(run.run_id)
    assert not terminated_early
    assert (record.status, record.error_code) == (RunStatus.CANCELLED, "cancelled")


@pytest.mark.parametrize("reason", ["timeout", "cancel"])
def test_tick_force_stop_kills_the_programs_the_run_recorded_after_its_process(tmp_path: Path, reason: str) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(
        tmp_path, clock=clock, timeout_seconds=60 if reason == "timeout" else 0, cancel_grace_seconds=0
    )
    launcher = FakeLauncher(engine, mode="hang")
    run = submit(engine, "echo", {"text": "a"})
    events: list[str] = []

    def kill_recorded(path: Path, *, just_stopped: bool) -> KillReport:
        terminated = launcher.processes[run.run_id].killed
        events.append(f"kill {path.name} after kill={terminated}, just_stopped={just_stopped}")
        return KillReport(killed=(1,))

    worker = dispatcher(engine, launcher, clock)
    worker.kill_recorded = kill_recorded
    worker.tick()
    if reason == "cancel":
        engine.store.request_cancel(run.run_id)
    clock.advance(61)

    # Act
    worker.tick()

    # Assert
    assert events == [f"kill {run.run_id}.pids after kill=True, just_stopped=True"]


def test_tick_orphan_of_a_stopped_worker_is_abandoned_when_its_process_is_gone(tmp_path: Path) -> None:
    # Arrange: a run claimed by a worker that no longer holds its worker lock, with no process holding the run lock
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    orphan = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-dead")

    # Act
    dispatcher(engine, FakeLauncher(engine, mode="hang"), clock).tick()

    # Assert
    record = engine.store.get(orphan.run_id)
    assert (record.status, record.error_code) == (RunStatus.FAILED, "abandoned")


def test_tick_live_orphan_keeps_its_slot_reserved(tmp_path: Path) -> None:
    # Arrange: the dead worker's run process still holds its run lock
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=1)
    orphan = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-dead")
    run_lock = FileLock(engine.locks.run_lock_path(orphan.run_id))
    run_lock.try_acquire()
    waiting = submit(engine, "echo", {"text": "b"})
    launcher = FakeLauncher(engine, mode="hang")

    # Act
    dispatcher(engine, launcher, clock).tick()

    # Assert
    assert launcher.launched == []
    assert engine.store.get(orphan.run_id).status is RunStatus.RUNNING
    assert engine.store.get(waiting.run_id).status is RunStatus.QUEUED
    run_lock.release()


def test_tick_runs_of_a_live_worker_are_left_alone(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, max_concurrent=2)
    other = dispatcher(engine, FakeLauncher(engine, mode="hang"), clock, worker_id="w-other")
    other.start()
    theirs = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-other")

    # Act
    dispatcher(engine, FakeLauncher(engine, mode="hang"), clock).tick()

    # Assert
    assert engine.store.get(theirs.run_id).status is RunStatus.RUNNING
    other.stop()


def test_run_forever_ticks_until_stopped_and_waits_for_children(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, poll_seconds=0.01)
    run = submit(engine, "echo", {"text": "a"})
    worker = Dispatcher(engine=engine, launcher=FakeLauncher(engine), log=LogContext.start("trk-w"))
    stop = threading.Event()
    thread = threading.Thread(target=worker.run_forever, args=(stop,), kwargs={"wait_seconds": 1})

    # Act
    thread.start()
    deadline = time.monotonic() + 5
    while engine.store.get(run.run_id).status is not RunStatus.SUCCEEDED and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    thread.join(5)

    # Assert
    assert engine.store.get(run.run_id).status is RunStatus.SUCCEEDED
    assert not thread.is_alive()
    assert not worker.children


def test_stop_waits_for_children_then_leaves_the_rest_running(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, poll_seconds=0.01)
    launcher = FakeLauncher(engine, mode="hang")
    submit(engine, "echo", {"text": "a"})
    worker = Dispatcher(engine=engine, launcher=launcher, log=LogContext.start("trk-w"))
    worker.start()
    worker.tick()

    # Act
    worker.stop(wait_seconds=0.05)

    # Assert
    assert len(worker.children) == 1
    assert engine.locks.slots.free() == 1


def test_housekeeping_prunes_old_runs_logs_and_stale_lock_files(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    old = submit(engine, "echo", {"text": "a"})
    engine.store.request_cancel(old.run_id)
    logs_dir = engine.config.paths.logs_dir
    logs_dir.mkdir(parents=True, exist_ok=True)
    old_log = logs_dir / "run-old.log"
    old_log.write_text("x", encoding="utf-8")
    old_events = logs_dir / "run-old-events.jsonl"
    old_events.write_text("{}", encoding="utf-8")
    daily_events = logs_dir / "events.jsonl"
    daily_events.write_text("{}", encoding="utf-8")
    lock_file = engine.locks.run_lock_path("run-old")
    lock_file.parent.mkdir(parents=True)
    lock_file.write_text("", encoding="utf-8")
    past = clock.current.timestamp() - 40 * 86400
    for path in (old_log, old_events, daily_events, lock_file):
        os.utime(path, (past, past))
    clock.advance(40 * 86400)
    worker = dispatcher(engine, FakeLauncher(engine), clock)

    # Act
    worker.tick()

    # Assert
    assert engine.store.list_runs() == []
    assert not old_log.exists()
    assert not old_events.exists()
    assert daily_events.exists()  # the daily file rotates by itself; only run files are pruned here
    assert not lock_file.exists()


def test_housekeeping_kills_what_ended_runs_left_and_removes_their_pids_files(tmp_path: Path) -> None:
    # Arrange: one run's process still holds its run lock; one is dead but its live worker hasn't recorded that yet; one
    # has ended
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    live_lock = FileLock(engine.locks.run_lock_path("run-live"))
    live_lock.try_acquire()
    unrecorded = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-other")
    other_worker = FileLock(engine.locks.worker_lock_path("w-other"))
    other_worker.try_acquire()
    names = ("run-live", unrecorded.run_id, "run-gone")
    paths = [engine.locks.run_pids_path(name) for name in names]
    for path in paths:
        path.write_text("123 a\n", encoding="utf-8")
    killer = Killer(engine)
    worker = dispatcher(engine, FakeLauncher(engine), clock)
    worker.kill_recorded = killer

    # Act
    worker.tick()

    # Assert
    assert killer.calls == [("run-gone", None)]
    assert [path.exists() for path in paths] == [True, True, False]
    live_lock.release()
    other_worker.release()


def test_remove_older_skips_held_lock_files(tmp_path: Path) -> None:
    # Arrange
    held = FileLock(tmp_path / "held.lock")
    held.try_acquire()
    future = time.time() + 10

    # Act
    removed = remove_older(tmp_path, future, ("*.lock",), skip_locked=True)

    # Assert
    assert removed == 0
    held.release()


def test_subprocess_launcher_appends_the_run_id(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = submit(engine, "echo", {"text": "a"})
    out = tmp_path / "args.txt"
    script = f"import sys, pathlib; pathlib.Path(r'{out}').write_text(sys.argv[-1])"
    launcher = SubprocessLauncher([sys.executable, "-c", script])

    # Act
    process = launcher.launch(run)
    deadline = time.monotonic() + 30
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)

    # Assert
    assert process.poll() == 0
    assert out.read_text(encoding="utf-8") == run.run_id


@pytest.fixture(autouse=True)
def _no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)


def test_start_waits_out_a_process_looking_at_its_lock(tmp_path: Path) -> None:
    # Arrange: something holds the worker's lock for a moment, as counting the workers does
    engine = make_engine(tmp_path)
    looking = FileLock(engine.locks.worker_lock_path("w-test"))
    looking.try_acquire()
    threading.Timer(0.1, looking.release).start()
    worker = dispatcher(engine, FakeLauncher(engine), FakeClock())

    # Act
    worker.start()

    # Assert
    assert engine.locks.live_workers() == 1
    worker.stop()
    assert engine.locks.live_workers() == 0


def test_start_refuses_a_worker_id_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr("project_action_hub.core.tasking.dispatcher.WORKER_LOCK_WAIT_SECONDS", 0.05)
    engine = make_engine(tmp_path)
    first, second = (dispatcher(engine, FakeLauncher(engine), FakeClock()) for _ in range(2))
    first.start()

    # Act / Assert
    with pytest.raises(RuntimeError, match="already running"):
        second.start()
    first.stop()


def test_housekeeping_removes_only_old_unheld_worker_lock_files(tmp_path: Path) -> None:
    # Arrange: a long-running worker, a worker gone for days, and one that has made its file but not locked it yet
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    running = FileLock(engine.locks.worker_lock_path("w-running"))
    running.try_acquire()
    gone, starting = engine.locks.worker_lock_path("w-gone"), engine.locks.worker_lock_path("w-starting")
    gone.touch()
    starting.touch()
    now = clock.current.timestamp()
    for path, age in ((running.path, 3 * 86400), (gone, 3 * 86400), (starting, 0)):
        os.utime(path, (now - age, now - age))

    # Act
    dispatcher(engine, FakeLauncher(engine), clock).tick()

    # Assert
    assert (running.path.exists(), gone.exists(), starting.exists()) == (True, False, True)
    running.release()


@pytest.mark.parametrize(
    ("age", "pid", "status"),
    [
        (29, None, RunStatus.RUNNING),
        (30, None, RunStatus.FAILED),
        (0, 4242, RunStatus.FAILED),
    ],
    ids=["process_may_be_starting", "never_started", "process_started_and_died"],
)
def test_reconcile_orphans_gives_a_starting_process_time(
    tmp_path: Path, age: int, pid: int | None, status: RunStatus
) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    run = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-dead")
    if pid is not None:
        engine.store.set_pid(run.run_id, pid)
    clock.advance(age)

    # Act
    live = reconcile_orphans(engine, LogContext.start(), starting_seconds=30)

    # Assert
    assert engine.store.get(run.run_id).status is status
    assert len(live) == (status is RunStatus.RUNNING)


def test_reconcile_orphans_at_once_records_a_dead_run_once(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-dead")
    start = threading.Barrier(4)

    def reconcile() -> None:
        start.wait()
        reconcile_orphans(engine, LogContext.start())

    threads = [threading.Thread(target=reconcile) for _ in range(4)]

    # Act
    with caplog.at_level("ERROR"):
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    # Assert
    assert engine.store.get(run.run_id).error_code == "abandoned"
    assert len([r for r in caplog.records if "abandoned by stopped worker" in r.getMessage()]) == 1


def test_reconcile_orphans_leaves_an_attempt_claimed_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: after the runs were read, the dead worker's run was queued again and claimed by another worker
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-dead")
    stale = engine.store.running()
    engine.store.requeue(run.run_id, delay_seconds=0, error_code="timeout", error_message="slow")
    claim(engine, run, worker_id="w-new")
    monkeypatch.setattr(engine.store, "running", lambda: stale)
    killer = Killer(engine)

    # Act
    reconcile_orphans(engine, LogContext.start(), kill=killer)

    # Assert
    assert killer.calls == []
    record = engine.store.get(run.run_id)
    assert (record.status, record.worker_id, record.attempt) == (RunStatus.RUNNING, "w-new", 2)


def test_tick_dead_process_has_its_programs_killed_before_the_run_is_abandoned(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    run = submit(engine, "echo", {"text": "a"})
    killer = Killer(engine)
    worker = dispatcher(engine, FakeLauncher(engine, mode="die"), clock)
    worker.kill_recorded = killer

    # Act
    worker.tick()
    worker.tick()

    # Assert
    assert killer.calls == [(run.run_id, RunStatus.RUNNING)]
    assert engine.store.get(run.run_id).error_code == "abandoned"


def test_tick_process_that_recorded_its_end_has_nothing_killed(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    submit(engine, "echo", {"text": "a"})
    killer = Killer(engine)
    worker = dispatcher(engine, FakeLauncher(engine), clock)
    worker.kill_recorded = killer

    # Act
    worker.tick()
    worker.tick()

    # Assert
    assert killer.calls == []


def test_tick_dead_process_whose_run_lock_is_held_is_recorded_at_a_later_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("project_action_hub.core.tasking.orphans.RUN_LOCK_WAIT_SECONDS", 0.01)
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    run = submit(engine, "echo", {"text": "a"})
    worker = dispatcher(engine, FakeLauncher(engine, mode="die"), clock)
    worker.tick()
    held = FileLock(engine.locks.run_lock_path(run.run_id))
    held.try_acquire()

    # Act
    worker.tick()
    while_held = engine.store.get(run.run_id).status
    held.release()
    worker.tick()

    # Assert
    assert while_held is RunStatus.RUNNING
    assert engine.store.get(run.run_id).error_code == "abandoned"
    assert engine.locks.slots.free() == 1


def test_reconcile_orphans_kills_the_programs_of_a_dead_run_before_recording_it(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}, lock_key="a"), worker_id="w-dead")
    killer = Killer(engine)

    # Act
    reconcile_orphans(engine, LogContext.start(), kill=killer)
    reconcile_orphans(engine, LogContext.start(), kill=killer)

    # Assert
    assert killer.calls == [(run.run_id, RunStatus.RUNNING)]
    assert engine.store.get(run.run_id).error_code == "abandoned"


def test_reconcile_orphans_while_someone_else_kills_leaves_the_run_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: the first one is still killing when the second one looks
    monkeypatch.setattr("project_action_hub.core.tasking.orphans.RUN_LOCK_WAIT_SECONDS", 0.01)
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-dead")
    second = Killer(engine)
    seen: list[list[RunRecord]] = []

    def slow_kill(path: Path, *, just_stopped: bool) -> KillReport:
        seen.append(reconcile_orphans(engine, LogContext.start(), kill=second))
        return KillReport()

    # Act
    first = reconcile_orphans(engine, LogContext.start(), kill=slow_kill)

    # Assert
    assert [[r.run_id for r in live] for live in seen] == [[run.run_id]]
    assert (first, second.calls) == ([], [])
    assert engine.store.get(run.run_id).error_code == "abandoned"


@pytest.mark.parametrize(
    ("report", "error", "message"),
    [
        (KillReport(killed=(7,)), None, "Killed what the run's process left running (pid 7)"),
        (KillReport(unsure=(7, 8)), None, "Process 7, 8 may be a program the run left running"),
        (KillReport(alive=(7,)), None, "Couldn't kill process 7"),
        (KillReport(), PermissionError("in use"), "Couldn't kill the programs the run's process left running: in use"),
    ],
    ids=["killed", "unsure", "alive", "unreadable"],
)
def test_reconcile_orphans_logs_what_it_killed_or_couldnt_and_records_the_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, report: KillReport, error: OSError | None, message: str
) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}), worker_id="w-dead")

    # Act
    with caplog.at_level("INFO"):
        reconcile_orphans(engine, LogContext.start(), kill=Killer(engine, report, error))

    # Assert
    assert message in caplog.text
    assert engine.store.get(run.run_id).error_code == "abandoned"


def test_housekeeping_removes_the_output_folder_with_its_run(tmp_path: Path) -> None:
    # Arrange: a run that finished 40 days ago, and one of today
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    old = submit(engine, "echo", {"text": "a"})
    engine.store.request_cancel(old.run_id)
    clock.advance(40 * 86400)
    new = submit(engine, "echo", {"text": "a"}, priority=0)
    engine.store.request_cancel(new.run_id)
    folders = [engine.config.paths.output_dir / run.run_id for run in (old, new)]
    past = clock.current.timestamp() - 40 * 86400
    for folder in folders:
        folder.mkdir()
        os.utime(folder, (past, past))

    # Act
    dispatcher(engine, FakeLauncher(engine), clock).tick()

    # Assert
    assert [folder.exists() for folder in folders] == [False, True]


def test_tick_never_times_out_a_repository_task_run(tmp_path: Path) -> None:
    # Arrange: the worker retries what it times out, so the run enforces its own timeout, by its manifest's retry rule
    onboard_tool_repo(tmp_path)
    app = make_app(tmp_path, timeout_seconds=60, max_attempts=3)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=LogContext.start())
    now = 0.0
    launcher = FakeLauncher(internals(app).engine, mode="hang")
    dispatcher = Dispatcher(
        engine=internals(app).engine, launcher=launcher, log=LogContext.start(), monotonic=lambda: now
    )
    dispatcher.start()
    dispatcher.tick()

    # Act
    now = 1000.0
    dispatcher.tick()

    # Assert
    record = app.queue.get(run.run_id)
    assert (record.status, record.attempt) == (RunStatus.RUNNING, 1)
    assert dispatcher.children[run.run_id].stop_reason == ""
