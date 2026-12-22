"""Housekeeping: deleting old runs, their output folders and logs, and the lock and pids files nobody needs any more.
The dispatcher calls housekeep() every hour.
"""

import contextlib
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from project_action_hub.core.logging import RUN_LOG_PATTERNS, LogContext
from project_action_hub.core.tasking.engine import Engine
from project_action_hub.core.tasking.locks import FileLock, is_locked
from project_action_hub.core.tasking.models import RunStatus
from project_action_hub.core.tasking.orphans import RUN_LOCK_WAIT_SECONDS, KillRecorded, find_run, kill_programs
from project_action_hub.core.tasking.outputs import remove_old_outputs

STALE_LOCK_SECONDS = 86400.0


def housekeep(engine: Engine, log: LogContext, kill: KillRecorded) -> None:
    """One clean-up. `kill` kills the programs an ended run left running."""
    config = engine.config
    removed = engine.store.prune(older_than_days=config.settings.tasks.history_keep_days)
    kept_since = engine.clock.now() - timedelta(days=config.settings.tasks.history_keep_days)
    outputs = remove_old_outputs(config.paths.output_dir, kept_since.timestamp(), engine.store.stored)
    cutoff = engine.clock.now() - timedelta(days=config.settings.logging.retention_days)
    logs = remove_older(config.paths.logs_dir, cutoff.timestamp(), RUN_LOG_PATTERNS)
    # A worker's lock file is new when it starts, so a day-old one nobody holds can't be a starting worker's.
    stale = engine.clock.now().timestamp() - STALE_LOCK_SECONDS
    locks = sum(
        remove_older(folder, stale, ("*.lock",), skip_locked=True)
        for folder in (engine.locks.root / "runs", engine.locks.workers)
    )
    locks += _remove_stale_pids(engine, log, kill)
    if removed or outputs or logs or locks:
        log.info(
            f"Housekeeping: {removed} old run(s), {outputs} output folder(s), {logs} run log file(s),"
            f" {locks} lock file(s) removed",
            "worker.housekeeping",
        )


def _remove_stale_pids(engine: Engine, log: LogContext, kill: KillRecorded) -> int:
    """Kill what's left of runs that ended, and delete their pids files. A running run's file stays, whether its
    process lives or not: whoever records its end handles it (abandon)."""
    removed = 0
    for path in (engine.locks.root / "runs").glob("*.pids"):
        run_id = path.stem
        lock = FileLock(engine.locks.run_lock_path(run_id))
        if is_locked(lock.path):
            continue
        with contextlib.suppress(TimeoutError), lock.hold(RUN_LOCK_WAIT_SECONDS):
            run = find_run(engine, run_id)
            if run is not None and run.status is RunStatus.RUNNING:
                continue
            kill_programs(engine, run_id, log.child(run_id=run_id), kill)
            removed += not path.exists()
    return removed


def remove_older(folder: Path, before: float, patterns: Sequence[str], *, skip_locked: bool = False) -> int:
    """Delete files in `folder` matching `patterns` last changed before `before` (a timestamp). A file that can't be
    deleted (in use) is skipped; with `skip_locked`, so is a lock file someone holds."""
    removed = 0
    for pattern in patterns:
        for path in folder.glob(pattern):
            try:
                if path.stat().st_mtime < before and not (skip_locked and is_locked(path)):
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    return removed
