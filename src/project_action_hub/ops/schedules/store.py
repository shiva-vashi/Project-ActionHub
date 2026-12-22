"""ScheduleStore: the schedules in SQLite, and which of them are due.

A schedule's `next_run_at` is what makes each due time count once. Whoever deals with a due time, by queueing a run or
by skipping it, moves next_run_at on in the same transaction, and only if it's still the time they saw. So of several
workers exactly one wins, and a crash leaves both the run and the move, or neither.

Creating, resuming and editing a schedule set next_run_at to a time after now, so none of them ever makes a run due at
once.
"""

import json
import sqlite3
from collections.abc import Collection, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from project_action_hub.core.clock import Clock, to_iso
from project_action_hub.core.db import connect, transaction
from project_action_hub.core.exceptions import AppError, ScheduleNotFoundError
from project_action_hub.core.tasking import RunRecord
from project_action_hub.ops.schedules.timing import Timing

MAX_ID = 2**63 - 1  # what the database's integer holds


class SkipKind(StrEnum):
    """Why a due time queued nothing."""

    PREVIOUS_RUN = "previous_run"  # the schedule's previous run was still queued or running
    MISSED = "missed"  # nothing queued it in time
    INVALID = "invalid"  # the repository, the task or the inputs can't be used


class DueTimeTakenError(AppError):
    """Another worker dealt with the due time, or the schedule was changed, paused or deleted meanwhile."""


@dataclass(frozen=True)
class Skip:
    """The last due time that queued nothing."""

    at: str
    kind: SkipKind
    reason: str


@dataclass(frozen=True)
class Schedule:
    schedule_id: int
    repo: str
    task: str
    inputs: dict[str, Any]
    dry_run: bool
    timing: Timing
    next_run_at: str | None  # None while paused
    last_run_id: str | None
    last_run_at: str | None  # when that run was queued
    last_run: RunRecord | None  # None also when housekeeping deleted it
    skipped: Skip | None
    created_at: str
    updated_at: str

    @property
    def enabled(self) -> bool:
        return self.next_run_at is not None

    @property
    def skipped_since_last_run(self) -> bool:
        """Whether the last thing that happened was a skip, not a run."""
        return self.skipped is not None and self.skipped.at > (self.last_run_at or "")


class ScheduleStore:
    def __init__(self, path: Path, clock: Clock) -> None:
        self.path = path
        self.clock = clock

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.path)) as conn:
            yield conn

    def _now(self) -> str:
        return to_iso(self.clock.now())

    def _next(self, timing: Timing) -> str:
        return to_iso(timing.next_after(self.clock.now(), self.clock.local))

    # Managing

    def create(  # noqa: PLR0913 - one keyword per column the caller sets
        self, *, repo: str, task: str, inputs: Mapping[str, Any], dry_run: bool, timing: Timing, enabled: bool
    ) -> Schedule:
        now = self._now()
        with self._connect() as conn:
            schedule_id = conn.execute(
                "INSERT INTO schedules (repo, task, inputs, dry_run, timing, next_run_at, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    repo,
                    task,
                    json.dumps(inputs),
                    int(dry_run),
                    timing.model_dump_json(),
                    self._next(timing) if enabled else None,
                    now,
                    now,
                ),
            ).lastrowid
            assert schedule_id is not None  # noqa: S101 - an INSERT always sets it
            return self._get(conn, schedule_id)

    def get(self, schedule_id: int) -> Schedule:
        with self._connect() as conn:
            return self._get(conn, schedule_id)

    def all(self) -> list[Schedule]:
        """Every schedule, by repository, task and ID."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM schedules ORDER BY repo, task, schedule_id").fetchall()
            return self._with_runs(conn, rows)

    def update(
        self,
        schedule_id: int,
        *,
        inputs: Mapping[str, Any] | None = None,
        dry_run: bool | None = None,
        timing: Timing | None = None,
        enabled: bool | None = None,
    ) -> Schedule:
        """Change what's given. Unless nothing changes, the next run is the first due time after now: a time already
        due is dropped. A schedule that stays paused has none."""
        with self._connect() as conn, transaction(conn, immediate=True):
            old = self._get(conn, schedule_id)
            new_timing = old.timing if timing is None else timing
            new_enabled = old.enabled if enabled is None else enabled
            edited = any(value is not None for value in (inputs, dry_run, timing))
            if edited or new_enabled != old.enabled:
                conn.execute(
                    "UPDATE schedules SET inputs = ?, dry_run = ?, timing = ?, next_run_at = ?, updated_at = ?"
                    " WHERE schedule_id = ?",
                    (
                        json.dumps(old.inputs if inputs is None else inputs),
                        int(old.dry_run if dry_run is None else dry_run),
                        new_timing.model_dump_json(),
                        self._next(new_timing) if new_enabled else None,
                        self._now(),
                        schedule_id,
                    ),
                )
            return self._get(conn, schedule_id)

    def delete(self, schedule_id: int) -> Schedule:
        """Delete the schedule, not its runs. Returns what it was."""
        with self._connect() as conn, transaction(conn, immediate=True):
            schedule = self._get(conn, schedule_id)
            conn.execute("DELETE FROM schedules WHERE schedule_id = ?", (schedule_id,))
        return schedule

    # Due times

    def any_due(self) -> bool:
        """Whether a schedule is due. Only reads, so it's cheap to ask often."""
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM schedules WHERE next_run_at <= ? LIMIT 1", (self._now(),)).fetchone()
        return row is not None

    def due(self) -> list[Schedule]:
        """The schedules whose next run is due, the longest due first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM schedules WHERE next_run_at <= ? ORDER BY next_run_at, schedule_id", (self._now(),)
            ).fetchall()
            return self._with_runs(conn, rows)

    def claim(self, conn: sqlite3.Connection, run_id: str, schedule: Schedule, following: datetime) -> None:
        """Take the due time `schedule` was read with for the run `run_id`, in the transaction that stores that run.
        Raises DueTimeTakenError when it's gone."""
        taken = conn.execute(
            "UPDATE schedules SET next_run_at = ?, last_run_id = ?, last_run_at = ?"
            " WHERE schedule_id = ? AND next_run_at = ?",
            (to_iso(following), run_id, self._now(), schedule.schedule_id, schedule.next_run_at),
        ).rowcount
        if not taken:
            raise DueTimeTakenError(f"Schedule {schedule.schedule_id}: its run of {schedule.next_run_at} is taken")

    def skip(self, schedule: Schedule, following: datetime, skipped: Skip) -> bool:
        """Record that a due time queued nothing, and go on to `following`. False when it's gone."""
        with self._connect() as conn:
            return bool(
                conn.execute(
                    "UPDATE schedules SET next_run_at = ?, skipped_at = ?, skip_kind = ?, skip_reason = ?"
                    " WHERE schedule_id = ? AND next_run_at = ?",
                    (
                        to_iso(following),
                        skipped.at,
                        skipped.kind,
                        skipped.reason,
                        schedule.schedule_id,
                        schedule.next_run_at,
                    ),
                ).rowcount
            )

    def move_on(self, schedule: Schedule, following: datetime) -> None:
        """Go on to `following` without a run or a skip: the stored time isn't one of the schedule's any more."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE schedules SET next_run_at = ? WHERE schedule_id = ? AND next_run_at = ?",
                (to_iso(following), schedule.schedule_id, schedule.next_run_at),
            )

    # Reading rows

    def _get(self, conn: sqlite3.Connection, schedule_id: int) -> Schedule:
        row = (
            conn.execute("SELECT * FROM schedules WHERE schedule_id = ?", (schedule_id,)).fetchone()
            if 0 < schedule_id <= MAX_ID
            else None
        )
        if row is None:
            raise ScheduleNotFoundError(f"No schedule {schedule_id}")
        return self._with_runs(conn, [row])[0]

    @staticmethod
    def _with_runs(conn: sqlite3.Connection, rows: Collection[sqlite3.Row]) -> list[Schedule]:
        """The schedules in `rows`, each with its last run if that's still stored."""
        run_ids = json.dumps([row["last_run_id"] for row in rows if row["last_run_id"]])
        runs = {
            row["run_id"]: RunRecord.from_row(row)
            for row in conn.execute(
                "SELECT * FROM task_runs WHERE run_id IN (SELECT value FROM json_each(?))", (run_ids,)
            )
        }
        return [
            Schedule(
                schedule_id=row["schedule_id"],
                repo=row["repo"],
                task=row["task"],
                inputs=json.loads(row["inputs"]),
                dry_run=bool(row["dry_run"]),
                timing=Timing.model_validate_json(row["timing"]),
                next_run_at=row["next_run_at"],
                last_run_id=row["last_run_id"],
                last_run_at=row["last_run_at"],
                last_run=runs.get(row["last_run_id"]),
                skipped=Skip(row["skipped_at"], SkipKind(row["skip_kind"]), row["skip_reason"])
                if row["skipped_at"]
                else None,
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]
