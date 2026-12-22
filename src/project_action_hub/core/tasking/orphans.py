"""Cleaning up after runs whose process is gone: killing the programs it left running, then recording the run as
abandoned. Any worker does this, and any interface that reads the runs (reconcile_orphans).
"""

from collections.abc import Container, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Protocol

from project_action_hub.core.clock import to_iso
from project_action_hub.core.exceptions import RunNotFoundError
from project_action_hub.core.logging import ErrorCode, LogContext
from project_action_hub.core.pids_file import KillReport, kill_recorded
from project_action_hub.core.tasking.engine import Engine
from project_action_hub.core.tasking.locks import FileLock, LockFolder, is_locked
from project_action_hub.core.tasking.models import RunRecord, RunStatus
from project_action_hub.core.tasking.store import RunStore

RUN_LOCK_WAIT_SECONDS = 1.0  # for the lock of a run whose process is gone: others only look at it, for a moment


class KillRecorded(Protocol):
    """pids_file.kill_recorded, or a test's stand-in."""

    def __call__(self, path: Path, /, *, just_stopped: bool) -> KillReport:
        """Kill the programs in the pids file `path`. `just_stopped`: the run's process was killed a moment ago."""


def kill_programs(pids_file: Path, log: LogContext, kill: KillRecorded, *, just_stopped: bool = False) -> None:
    """Kill the programs in a run's pids file, and log what was killed and what couldn't be. Never raises OSError."""
    try:
        report = kill(pids_file, just_stopped=just_stopped)
    except OSError as exc:
        log.warning(f"Couldn't kill the programs the run's process left running: {exc}", "task.kill_programs")
        return
    if report.killed:
        log.info(f"Killed what the run's process left running (pid {_ids(report.killed)})", "task.kill_programs")
    if report.unsure:
        log.warning(
            f"Process {_ids(report.unsure)} may be a program the run left running. It wasn't killed, because nothing"
            " tells whether it's that program or another one that got its process ID",
            "task.kill_programs",
        )
    if report.alive:
        log.warning(f"Couldn't kill process {_ids(report.alive)}, which the run left running", "task.kill_programs")


def _ids(pids: Sequence[int]) -> str:
    return ", ".join(str(pid) for pid in pids)


def find_run(store: RunStore, run_id: str) -> RunRecord | None:
    try:
        return store.get(run_id)
    except RunNotFoundError:
        return None


def abandon(  # noqa: PLR0913 - what's recorded, and how to kill
    store: RunStore,
    locks: LockFolder,
    run: RunRecord,
    log: LogContext,
    message: str,
    *,
    exit_code: int | None = None,
    kill: KillRecorded = kill_recorded,
) -> bool:
    """Kill the programs a dead run's process left running, then record the run as abandoned, which frees its lock key.
    False when it isn't running for that worker any more; TimeoutError when its run lock is held, by its process or by
    someone else doing this. Nothing is recorded then.

    It holds the run's lock meanwhile, so nobody takes these programs' pids file for that of a later attempt, and no
    attempt starts in between."""
    with FileLock(locks.run_lock_path(run.run_id)).hold(RUN_LOCK_WAIT_SECONDS):
        current = find_run(store, run.run_id)
        if current is None or current.status is not RunStatus.RUNNING or current.worker_id != run.worker_id:
            return False
        kill_programs(locks.run_pids_path(run.run_id), log, kill)
        return store.finish(
            run.run_id,
            RunStatus.FAILED,
            worker_id=run.worker_id,
            exit_code=exit_code,
            error_code=ErrorCode.ABANDONED,
            error_message=message,
        )


def reconcile_orphans(  # noqa: PLR0913 - every option is a keyword with a default
    engine: Engine,
    log: LogContext,
    *,
    worker_id: str = "",
    ignore: Container[str] = (),
    starting_seconds: float = 0,
    kill: KillRecorded = kill_recorded,
) -> list[RunRecord]:
    """Record every running run whose worker and process are both gone as abandoned, once the programs it left running
    are killed; return the orphans whose process still runs. Skips `worker_id`'s own runs and the run IDs in `ignore`.
    A run claimed less than `starting_seconds` ago whose process hasn't recorded its ID counts as live: the process may
    be starting.

    Any number of processes may do this at once: each run's end is recorded, and logged, by exactly one of them."""
    live: list[RunRecord] = []
    starting_since = to_iso(engine.clock.now() - timedelta(seconds=starting_seconds))
    for run in engine.store.running():
        if run.run_id in ignore or not run.worker_id or run.worker_id == worker_id:
            continue
        if is_locked(engine.locks.worker_lock_path(run.worker_id)):
            continue  # its worker is alive and looks after it
        if is_locked(engine.locks.run_lock_path(run.run_id)):
            live.append(run)
            continue
        if starting_seconds and run.pid is None and (run.started_at or "") > starting_since:
            live.append(run)
            continue
        run_log = log.child(run_id=run.run_id, task=run.task, tracking_id=run.tracking_id)
        message = f"Worker {run.worker_id} and the run's process stopped before it finished"
        try:
            recorded = abandon(engine.store, engine.locks, run, run_log, message, kill=kill)
        except TimeoutError:
            live.append(run)  # someone else is killing its programs now
            continue
        if recorded:
            run_log.error(
                f"{run.task}: abandoned by stopped worker {run.worker_id}",
                "task.abandoned",
                code=ErrorCode.ABANDONED,
            )
    return live
