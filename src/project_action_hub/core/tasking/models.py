"""Run and step records as stored in task_runs and task_steps."""

import json
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


FINISHED = frozenset({RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED})


class StepStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    task: str
    params: dict[str, Any]
    scope: str
    tracking_id: str
    source: str
    priority: int
    status: RunStatus
    exclusive: bool
    lock_key: str  # runs sharing a key never run at once; "": no lock
    dry_run: bool
    attempt: int
    max_attempts: int
    not_before: str | None
    cancel_requested: bool
    created_at: str
    started_at: str | None
    finished_at: str | None
    worker_id: str | None
    host: str | None
    pid: int | None
    exit_code: int | None
    error_code: str | None
    error_message: str | None
    result: Any

    @property
    def finished(self) -> bool:
        return self.status in FINISHED

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> RunRecord:
        return cls(
            run_id=row["run_id"],
            task=row["task"],
            params=json.loads(row["params"]),
            scope=row["scope"],
            tracking_id=row["tracking_id"],
            source=row["source"],
            priority=row["priority"],
            status=RunStatus(row["status"]),
            exclusive=bool(row["exclusive"]),
            lock_key=row["lock_key"],
            dry_run=bool(row["dry_run"]),
            attempt=row["attempt"],
            max_attempts=row["max_attempts"],
            not_before=row["not_before"],
            cancel_requested=bool(row["cancel_requested"]),
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            worker_id=row["worker_id"],
            host=row["host"],
            pid=row["pid"],
            exit_code=row["exit_code"],
            error_code=row["error_code"],
            error_message=row["error_message"],
            result=json.loads(row["result"]) if row["result"] is not None else None,
        )

    def describe(self) -> str:
        """One line for status listings."""
        error = f" [{self.error_code}] {self.error_message}" if self.error_code else ""
        scope = f" scope={self.scope}" if self.scope else ""
        return (
            f"{self.run_id} {self.status.upper():<9} {self.task}{scope} priority={self.priority} "
            f"attempt={self.attempt}/{self.max_attempts}{error}"
        )


@dataclass(frozen=True)
class StepRecord:
    run_id: str
    seq: int
    attempt: int
    name: str
    status: StepStatus
    started_at: str
    finished_at: str | None
    duration_ms: float | None
    error_code: str | None
    error_message: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> StepRecord:
        return cls(
            run_id=row["run_id"],
            seq=row["seq"],
            attempt=row["attempt"],
            name=row["name"],
            status=StepStatus(row["status"]),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            duration_ms=row["duration_ms"],
            error_code=row["error_code"],
            error_message=row["error_message"],
        )
