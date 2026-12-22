"""Dispatcher: the worker loop. It starts queued runs in priority order, one process per run, within the lock slots and
the rate limit, and looks after the processes it started: timeouts, cancellations, and processes that died.

When it stops a run by force (its timeout, or a cancel past cancel_grace_seconds), it kills the run's process, then
every program that process recorded in the run's pids file, with everything those programs started. A run whose process
ended on its own without a result gets the same: its programs are killed before it's recorded as abandoned.

Several workers may share one metadata_dir: the slot locks are shared, a run is claimed by exactly one of them, and
each holds a worker lock while it lives. If a worker dies, its runs are orphans: while their process lives (its run
lock is held) they keep a slot reserved; once it's gone too, any worker, or any interface that reads the runs, records
them as abandoned (reconcile_orphans).

A run that can't start because there aren't enough free slots blocks the runs behind it: an exclusive run
isn't starved by a stream of smaller ones. A run whose lock key a running run holds doesn't block them: it takes no
slot, and the runs behind it pass it until the key is free.
"""

import os
import socket
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from project_action_hub.core.logging import ErrorCode, LogContext
from project_action_hub.core.processes import kill_recorded
from project_action_hub.core.tasking.engine import Engine
from project_action_hub.core.tasking.housekeeping import housekeep
from project_action_hub.core.tasking.launcher import Launcher, RunProcess
from project_action_hub.core.tasking.locks import WORKER_LOCK_WAIT_SECONDS, FileLock, release_all
from project_action_hub.core.tasking.models import RunRecord, RunStatus
from project_action_hub.core.tasking.orphans import KillRecorded, abandon, kill_programs, reconcile_orphans

HOUSEKEEPING_SECONDS = 3600.0


@dataclass
class _Child:
    run: RunRecord
    process: RunProcess
    slots: list[FileLock]
    started: float  # monotonic
    timeout: float
    cancel_seen: float | None = None
    stop_reason: str = ""  # set when the dispatcher stopped it: "timeout" or "cancelled"


@dataclass
class Dispatcher:
    engine: Engine
    launcher: Launcher
    log: LogContext
    worker_id: str = field(default_factory=lambda: f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    host: str = field(default_factory=socket.gethostname)
    monotonic: Callable[[], float] = time.monotonic
    kill_recorded: KillRecorded = kill_recorded  # kills the programs in a run's pids file
    on_tick: Sequence[Callable[[], None]] = ()  # other periodic work, called at each pass: must not block or raise
    children: dict[str, _Child] = field(default_factory=dict)
    _worker_lock: FileLock | None = None
    _last_housekeeping: float | None = None

    def start(self) -> None:
        self._worker_lock = FileLock(self.engine.locks.worker_lock_path(self.worker_id))
        # Worker IDs are unique, so only a process counting the workers can be in the way, for a moment: try again.
        if not self._worker_lock.acquire(WORKER_LOCK_WAIT_SECONDS):
            raise RuntimeError(f"Worker {self.worker_id} is already running")
        self.log.info(f"Worker {self.worker_id} started", "worker.start")

    def stop(self, *, wait_seconds: float = 0) -> None:
        """Stop starting runs. Waits up to `wait_seconds` for running children, then leaves the rest running:
        they finish on their own and record their result."""
        deadline = self.monotonic() + wait_seconds
        while self.children and self.monotonic() < deadline:
            self._reap()
            time.sleep(min(0.1, self.engine.config.settings.tasks.poll_seconds))
        self._reap()
        for child in self.children.values():
            release_all(child.slots)
        if self._worker_lock:
            self._worker_lock.release()
        self.log.info(f"Worker {self.worker_id} stopped ({len(self.children)} run(s) left running)", "worker.stop")

    def run_forever(self, stop: threading.Event, *, wait_seconds: float = 0) -> None:
        self.start()
        try:
            while not stop.is_set():
                self.tick()
                stop.wait(self.engine.config.settings.tasks.poll_seconds)
        finally:
            self.stop(wait_seconds=wait_seconds)

    def tick(self) -> None:
        """One pass: reap finished children, enforce timeouts and cancels, clean up after dead workers, start
        what can start, then the other periodic work."""
        self._reap()
        self._watch()
        reserved = self._reconcile()
        self._housekeep()
        self._start_ready(reserved)
        for job in self.on_tick:
            job()

    # Children

    def _reap(self) -> None:
        for run_id, child in list(self.children.items()):
            code = child.process.poll()
            if code is None:
                continue
            try:
                self._after_exit(child, code)
            except TimeoutError:
                continue  # its run lock is still held; try again at the next pass
            release_all(child.slots)
            del self.children[run_id]

    def _after_exit(self, child: _Child, code: int) -> None:
        """Record how the run ended, if its process didn't."""
        store, run = self.engine.store, child.run
        log = self.log.child(run_id=run.run_id, task=run.task, tracking_id=run.tracking_id)
        if child.stop_reason == "cancelled":
            store.finish(
                run.run_id,
                RunStatus.CANCELLED,
                exit_code=code,
                error_code="cancelled",
                error_message="Stopped after the cancel grace period",
            )
        elif child.stop_reason == "timeout":
            message = f"Stopped after the {child.timeout:g} s timeout"
            if run.attempt < run.max_attempts:
                delay = self.engine.config.settings.tasks.retry_delay_seconds(run.attempt)
                store.requeue(run.run_id, delay_seconds=delay, error_code=ErrorCode.TIMEOUT, error_message=message)
            else:
                store.finish(
                    run.run_id, RunStatus.FAILED, exit_code=code, error_code=ErrorCode.TIMEOUT, error_message=message
                )
            log.warning(message, "task.timeout")
        elif abandon(
            self.engine,
            run,
            log,
            f"The run's process exited with code {code} without recording a result",
            exit_code=code,
            kill=self.kill_recorded,
        ):
            log.error(
                f"{run.task}: process exited with code {code} without a result",
                "task.abandoned",
                code=ErrorCode.ABANDONED,
            )

    def _watch(self) -> None:
        settings = self.engine.config.settings.tasks
        now = self.monotonic()
        for child in self.children.values():
            if child.stop_reason:
                continue
            if child.timeout and now - child.started > child.timeout:
                self._force_stop(child, "timeout")
            elif self.engine.store.is_cancel_requested(child.run.run_id):
                child.cancel_seen = child.cancel_seen or now
                if now - child.cancel_seen >= settings.cancel_grace_seconds:
                    self._force_stop(child, "cancelled")

    def _force_stop(self, child: _Child, reason: str) -> None:
        """Kill the run's process, then the programs it recorded: first, so it can't record their end as its own."""
        child.stop_reason = reason
        child.process.terminate()
        run = child.run
        log = self.log.child(run_id=run.run_id, task=run.task, tracking_id=run.tracking_id)
        kill_programs(self.engine, run.run_id, log, self.kill_recorded, just_stopped=True)

    def _reconcile(self) -> int:
        """Record orphans whose process is gone as abandoned; return the slots live orphans still need."""
        slots = self.engine.locks.slot_count
        orphans = reconcile_orphans(
            self.engine, self.log, worker_id=self.worker_id, ignore=self.children, kill=self.kill_recorded
        )
        return sum(slots if run.exclusive else 1 for run in orphans)

    def _start_ready(self, reserved: int) -> None:
        settings = self.engine.config.settings.tasks
        store = self.engine.store
        while True:
            if settings.rate_limit_per_minute and store.count_started_since(60) >= settings.rate_limit_per_minute:
                return
            run = store.next_ready()
            if run is None:
                return
            slots: list[FileLock] = []
            if settings.lock_enabled:
                taken = self.engine.locks.slots.acquire(exclusive=run.exclusive, reserved=reserved)
                if taken is None:
                    return  # not enough free slots: the runs behind it wait too
                slots = taken
            claimed = store.claim(run.run_id, worker_id=self.worker_id, host=self.host)
            if claimed is None:
                release_all(slots)
                continue  # another worker took it, or its lock key
            self._launch(claimed, slots)

    def _launch(self, run: RunRecord, slots: list[FileLock]) -> None:
        log = self.log.child(run_id=run.run_id, task=run.task, tracking_id=run.tracking_id, scope=run.scope)
        try:
            process = self.launcher.launch(run)
        except Exception as exc:  # one run that can't start mustn't stop the worker
            release_all(slots)
            expected = isinstance(exc, OSError)
            reason = str(exc) if expected else f"{type(exc).__name__}: {exc}"
            self.engine.store.finish(
                run.run_id,
                RunStatus.FAILED,
                error_code=ErrorCode.DEPENDENCY if expected else ErrorCode.UNKNOWN,
                error_message=f"Couldn't start the run's process: {reason}",
            )
            log.error(f"{run.task}: couldn't start its process", "task.launch", exc=exc)
            return
        spec = self.engine.registry.find(run.task)
        timeout = spec.timeout_seconds if spec and spec.timeout_seconds is not None else None
        self.children[run.run_id] = _Child(
            run=run,
            process=process,
            slots=slots,
            started=self.monotonic(),
            timeout=self.engine.config.settings.tasks.timeout_seconds if timeout is None else timeout,
        )
        log.info(f"Started {run.task} attempt {run.attempt}/{run.max_attempts} (pid {process.pid})", "task.started")

    # Housekeeping

    def _housekeep(self) -> None:
        now = self.monotonic()
        if self._last_housekeeping is not None and now - self._last_housekeeping < HOUSEKEEPING_SECONDS:
            return
        self._last_housekeeping = now
        housekeep(self.engine, self.log, self.kill_recorded)
