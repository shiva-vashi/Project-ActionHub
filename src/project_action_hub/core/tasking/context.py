"""TaskContext: what a running task receives. It carries the run, its log context, the config and the run's output
folder, and records each step in task_steps.

    def import_orders(ctx: TaskContext, params: ImportParams) -> dict[str, int]:
        with ctx.step("download") as log:
            rows = download(params.source, ctx=log)
        with ctx.step("save") as log:
            save(rows, ctx=log)
        return {"rows": len(rows)}

A step first checks whether the run was asked to cancel, and raises TaskCancelledError if so, so a cancelled run stops
at the next step boundary. Long steps can call ctx.check_cancelled() themselves.
"""

import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from project_action_hub.core.clock import Clock
from project_action_hub.core.config import LoadedConfig
from project_action_hub.core.exceptions import TaskCancelledError
from project_action_hub.core.logging import Category, ErrorInfo, LogContext
from project_action_hub.core.tasking.models import RunRecord, StepStatus


class RunTracker(Protocol):
    """What a running task may ask or record about its run; RunStore provides it."""

    def is_cancel_requested(self, run_id: str) -> bool:
        """Whether the run was asked to cancel."""

    def step_started(self, run_id: str, attempt: int, name: str) -> int:
        """Record that a step started; returns its number within the run."""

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
        """Record how the step `seq` ended."""


@dataclass(frozen=True)
class TaskContext:
    run: RunRecord
    log: LogContext
    config: LoadedConfig
    output_dir: Path  # <output_dir>/<run_id>: created before the task starts
    tracker: RunTracker
    clock: Clock
    pids_file: Path | None = None  # where a program the task starts keeps its process ID (see core.pids_file)

    @property
    def dry_run(self) -> bool:
        return self.run.dry_run

    def is_cancel_requested(self) -> bool:
        return self.tracker.is_cancel_requested(self.run.run_id)

    def check_cancelled(self) -> None:
        """Raise TaskCancelledError when the run was asked to cancel."""
        if self.is_cancel_requested():
            raise TaskCancelledError(f"Run {self.run.run_id} was cancelled")

    @contextmanager
    def step(self, name: str) -> Iterator[LogContext]:
        """Run one step: checks for cancellation, records it in task_steps, and logs it as a timed span.
        Yields the step's log context, to pass to everything the step calls."""
        self.check_cancelled()
        seq = self.tracker.step_started(self.run.run_id, self.run.attempt, name)
        started = time.perf_counter()

        def elapsed() -> float:
            return round((time.perf_counter() - started) * 1000, 3)

        try:
            with self.log.child(step=name).span(f"step.{name}", Category.STEP) as span:
                yield span
        except TaskCancelledError:
            self.tracker.step_finished(
                self.run.run_id, seq, StepStatus.CANCELLED, duration_ms=elapsed(), error_code="cancelled"
            )
            raise
        except BaseException as exc:
            info = ErrorInfo.from_exception(exc, with_stack=False)
            self.tracker.step_finished(
                self.run.run_id,
                seq,
                StepStatus.FAILED,
                duration_ms=elapsed(),
                error_code=info.code,
                error_message=info.message,
            )
            raise
        self.tracker.step_finished(self.run.run_id, seq, StepStatus.SUCCEEDED, duration_ms=elapsed())


type Step = tuple[str, Callable[[TaskContext, LogContext], None]]


def run_steps(ctx: TaskContext, steps: Sequence[Step]) -> None:
    """Run `steps` in order, each through ctx.step(): a pipeline in one call."""
    for name, function in steps:
        with ctx.step(name) as log:
            function(ctx, log)
