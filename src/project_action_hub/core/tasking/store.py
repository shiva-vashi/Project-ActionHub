"""RunStore: the queue, run status and step history in SQLite (task_runs, task_steps).

Every change that depends on a run's current status checks it in the same statement (`WHERE status = ...`), so two
processes changing the same run can't both win. Each call opens its own connection: SQLite connections are cheap,
and this keeps the store safe to share between threads.
"""

import json
import sqlite3
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

from project_action_hub.core.clock import Clock, to_iso
from project_action_hub.core.db import CORE_MIGRATIONS, MigrationSource, apply_migrations, connect, transaction
from project_action_hub.core.exceptions import InvalidRunStateError, RunNotFoundError
from project_action_hub.core.tasking.alerts import AlertRules
from project_action_hub.core.tasking.locks import FileLock
from project_action_hub.core.tasking.models import RunRecord, RunStatus, StepRecord, StepStatus

MIGRATE_LOCK_TIMEOUT = 30.0
READY = "status = 'queued' AND (not_before IS NULL OR not_before <= ?)"
# No running run holds this run's lock key.
LOCK_FREE = (
    "(task_runs.lock_key = '' OR NOT EXISTS (SELECT 1 FROM task_runs AS holder"
    " WHERE holder.status = 'running' AND holder.lock_key = task_runs.lock_key))"
)
DISPATCH_ORDER = "priority DESC, created_at, rowid"

# Other changes to store with a new run, given the connection and the run's ID: all or nothing, so an exception stores
# neither them nor the run.
type AlongWith = Callable[[sqlite3.Connection, str], None]


class RunStore:
    def __init__(self, path: Path, clock: Clock, alerts: AlertRules | None = None) -> None:
        self.path = path
        self.clock = clock
        self.alerts = alerts or AlertRules()

    def initialize(self, migrate_lock: Path, sources: Sequence[MigrationSource] = (CORE_MIGRATIONS,)) -> list[str]:
        """Create or upgrade the schema, under the migration lock."""
        with FileLock(migrate_lock).hold(MIGRATE_LOCK_TIMEOUT), self._connect() as conn:
            return apply_migrations(conn, sources, self.clock)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.path)) as conn:
            yield conn

    def _now(self) -> str:
        return to_iso(self.clock.now())

    # Queueing

    def enqueue(  # noqa: PLR0913 - one keyword per column the caller sets
        self,
        *,
        run_id: str,
        task: str,
        params: dict[str, Any],
        tracking_id: str,
        max_attempts: int,
        scope: str = "",
        source: str = "",
        priority: int = 0,
        exclusive: bool = False,
        lock_key: str = "",
        dry_run: bool = False,
        along_with: AlongWith | None = None,
    ) -> RunRecord:
        with self._connect() as conn, transaction(conn, immediate=True):
            if along_with is not None:
                along_with(conn, run_id)
            conn.execute(
                "INSERT INTO task_runs (run_id, task, params, scope, tracking_id, source, priority, status, exclusive,"
                " lock_key, dry_run, max_attempts, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    task,
                    json.dumps(params),
                    scope,
                    tracking_id,
                    source,
                    priority,
                    RunStatus.QUEUED,
                    int(exclusive),
                    lock_key,
                    int(dry_run),
                    max_attempts,
                    self._now(),
                ),
            )
        return self.get(run_id)

    def get(self, run_id: str) -> RunRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise RunNotFoundError(f"No run {run_id!r}")
        return RunRecord.from_row(row)

    def list_runs(
        self, *, statuses: Collection[RunStatus] = (), task: str | None = None, limit: int = 50
    ) -> list[RunRecord]:
        """Runs, newest first, optionally only with one of `statuses`, or of one task."""
        clauses: list[str] = []
        args: list[str] = []
        if statuses:
            clauses.append(f"status IN ({', '.join('?' * len(statuses))})")
            args.extend(str(status) for status in statuses)
        if task is not None:
            clauses.append("task = ?")
            args.append(task)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM task_runs {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",  # noqa: S608 - fixed clauses
                (*args, limit),
            ).fetchall()
        return [RunRecord.from_row(row) for row in rows]

    def stored(self, run_ids: Collection[str]) -> set[str]:
        """Which of the run IDs have a record."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id FROM task_runs WHERE run_id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(run_ids)),),
            ).fetchall()
        return {row["run_id"] for row in rows}

    def queue(self) -> list[RunRecord]:
        """Queued runs by priority, then age: the order they start in, except those waiting for a retry time or their
        lock key, which later runs pass."""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM task_runs WHERE status = 'queued' ORDER BY {DISPATCH_ORDER}"  # noqa: S608 - constant
            ).fetchall()
        return [RunRecord.from_row(row) for row in rows]

    def running(self) -> list[RunRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM task_runs WHERE status = 'running' ORDER BY started_at").fetchall()
        return [RunRecord.from_row(row) for row in rows]

    # Changing a queued run

    def request_cancel(self, run_id: str) -> RunRecord:
        """A queued run is cancelled at once; a running one is asked to stop (it checks between steps)."""
        now = self._now()
        with self._connect() as conn, transaction(conn, immediate=True):
            row = conn.execute("SELECT status FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFoundError(f"No run {run_id!r}")
            status = RunStatus(row["status"])
            if status is RunStatus.QUEUED:
                conn.execute(
                    "UPDATE task_runs SET status = 'cancelled', cancel_requested = 1, finished_at = ?,"
                    " error_code = 'cancelled', error_message = 'Cancelled before it started' WHERE run_id = ?",
                    (now, run_id),
                )
            elif status is RunStatus.RUNNING:
                conn.execute("UPDATE task_runs SET cancel_requested = 1 WHERE run_id = ?", (run_id,))
            else:
                raise InvalidRunStateError(f"Run {run_id} has already {status.value}; there's nothing to cancel")
        return self.get(run_id)

    def set_priority(self, run_id: str, priority: int) -> RunRecord:
        with self._connect() as conn:
            changed = conn.execute(
                "UPDATE task_runs SET priority = ? WHERE run_id = ? AND status = 'queued'", (priority, run_id)
            ).rowcount
        record = self.get(run_id)
        if not changed:
            raise InvalidRunStateError(
                f"Run {run_id} is {record.status.value}; only a queued run's priority can change"
            )
        return record

    # Dispatching

    def next_ready(self) -> RunRecord | None:
        """The queued run that should start next, if any is ready: its retry time has come and its lock key is free."""
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT * FROM task_runs WHERE {READY} AND {LOCK_FREE} ORDER BY {DISPATCH_ORDER} LIMIT 1",  # noqa: S608 - constants
                (self._now(),),
            ).fetchone()
        return RunRecord.from_row(row) if row else None

    def claim(self, run_id: str, *, worker_id: str, host: str) -> RunRecord | None:
        """Mark a queued run running for `worker_id`: the next attempt. None when another worker claimed it
        first, or a running run holds its lock key: one statement checks and claims, so two runs never share a key."""
        with self._connect() as conn:
            rows = conn.execute(
                "UPDATE task_runs SET status = 'running', attempt = attempt + 1, started_at = ?, finished_at = NULL,"  # noqa: S608 - constants
                " worker_id = ?, host = ?, pid = NULL, not_before = NULL WHERE run_id = ? AND status = 'queued'"
                f" AND {LOCK_FREE} RETURNING *",
                (self._now(), worker_id, host, run_id),
            ).fetchall()
        return RunRecord.from_row(rows[0]) if rows else None

    def set_pid(self, run_id: str, pid: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE task_runs SET pid = ? WHERE run_id = ? AND status = 'running'", (pid, run_id))

    def release_claim(self, run_id: str) -> bool:
        """Put a claimed run back in the queue without counting the attempt (it never started)."""
        with self._connect() as conn:
            return bool(
                conn.execute(
                    "UPDATE task_runs SET status = 'queued', attempt = attempt - 1, started_at = NULL,"
                    " worker_id = NULL, host = NULL, pid = NULL WHERE run_id = ? AND status = 'running'",
                    (run_id,),
                ).rowcount
            )

    def is_cancel_requested(self, run_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT cancel_requested FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
        return bool(row and row["cancel_requested"])

    def count_started_since(self, seconds: float) -> int:
        since = to_iso(self.clock.now() - timedelta(seconds=seconds))
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM task_runs WHERE started_at >= ?", (since,)).fetchone()
        return int(row[0])

    # Finishing

    def finish(  # noqa: PLR0913 - one keyword per column the caller sets
        self,
        run_id: str,
        status: RunStatus,
        *,
        exit_code: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        result: object = None,
        worker_id: str | None = None,
    ) -> bool:
        """Record a running run's end. False when it isn't running any more (someone else recorded it), or, given
        `worker_id`, when another worker claimed it since. The same transaction queues the end's alerts."""
        now = self._now()
        with self._connect() as conn, transaction(conn, immediate=True):
            recorded = bool(
                conn.execute(
                    "UPDATE task_runs SET status = ?, finished_at = ?, exit_code = ?, error_code = ?,"
                    " error_message = ?, result = ? WHERE run_id = ? AND status = 'running'"
                    " AND worker_id IS COALESCE(?, worker_id)",
                    (
                        str(status),
                        now,
                        exit_code,
                        error_code,
                        error_message,
                        json.dumps(result, default=str) if result is not None else None,
                        run_id,
                        worker_id,
                    ),
                ).rowcount
            )
            if recorded:
                self.alerts.queue(conn, run_id, status, now)
        return recorded

    def requeue(self, run_id: str, *, delay_seconds: float, error_code: str, error_message: str) -> bool:
        """Queue a failed attempt again, not before `delay_seconds` from now. False when it isn't running."""
        not_before = to_iso(self.clock.now() + timedelta(seconds=delay_seconds))
        with self._connect() as conn:
            return bool(
                conn.execute(
                    "UPDATE task_runs SET status = 'queued', not_before = ?, error_code = ?, error_message = ?,"
                    " worker_id = NULL, pid = NULL WHERE run_id = ? AND status = 'running'",
                    (not_before, error_code, error_message, run_id),
                ).rowcount
            )

    def prune(self, *, older_than_days: int) -> int:
        """Delete finished runs (and their steps) that finished more than `older_than_days` ago."""
        before = to_iso(self.clock.now() - timedelta(days=older_than_days))
        with self._connect() as conn:
            return conn.execute(
                "DELETE FROM task_runs WHERE status IN ('succeeded', 'failed', 'cancelled') AND finished_at < ?",
                (before,),
            ).rowcount

    # Steps

    def step_started(self, run_id: str, attempt: int, name: str) -> int:
        with self._connect() as conn, transaction(conn, immediate=True):
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM task_steps WHERE run_id = ?", (run_id,)
            ).fetchone()
            seq = int(row[0])
            conn.execute(
                "INSERT INTO task_steps (run_id, seq, attempt, name, status, started_at) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, seq, attempt, name, StepStatus.RUNNING, self._now()),
            )
        return seq

    def step_finished(  # noqa: PLR0913 - one keyword per column the caller sets
        self,
        run_id: str,
        seq: int,
        status: StepStatus,
        *,
        duration_ms: float,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE task_steps SET status = ?, finished_at = ?, duration_ms = ?, error_code = ?, error_message = ?"
                " WHERE run_id = ? AND seq = ?",
                (str(status), self._now(), duration_ms, error_code, error_message, run_id, seq),
            )

    def steps(self, run_id: str) -> list[StepRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM task_steps WHERE run_id = ? ORDER BY seq", (run_id,)).fetchall()
        return [StepRecord.from_row(row) for row in rows]
