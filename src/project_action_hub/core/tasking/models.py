"""Run and step records as task_runs and task_steps hold them (core.tasking.rows reads them)."""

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
