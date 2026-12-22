"""TaskQueue: what every interface calls to queue, read, cancel and re-prioritise runs.

A request is checked before anything is stored (RunSubmitter), so the console, the API and the web UI refuse the same
mistakes with the same messages. An internal task can't be queued here, only through its own call in tasks/.
"""

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking.engine import Engine
from project_action_hub.core.tasking.models import RunRecord, RunStatus, StepRecord
from project_action_hub.core.tasking.registry import TaskSpec
from project_action_hub.core.tasking.submission import RunSubmitter


class TaskQueue:
    def __init__(self, engine: Engine) -> None:
        self._registry, self._store, self._submitter = engine.registry, engine.store, RunSubmitter(engine)

    def tasks(self) -> list[TaskSpec]:
        """The tasks callers can queue by name: every registered task but the internal ones."""
        return self._registry.public()

    def submit(  # noqa: PLR0913 - one keyword per request option
        self,
        task: str,
        params: Mapping[str, Any] | None = None,
        *,
        ctx: LogContext,
        scope: str | None = None,
        priority: int | None = None,
        dry_run: bool = False,
        source: str = "",
    ) -> RunRecord:
        """Queue one run of `task`. Raises UnknownTaskError or InvalidRequestError; nothing is stored then."""
        self._registry.get_public(task)
        return self._submitter.submit(
            task, params, ctx=ctx, scope=scope, priority=priority, dry_run=dry_run, source=source
        )

    def submit_each(  # noqa: PLR0913 - one keyword per request option
        self,
        task: str,
        scopes: Sequence[str],
        params: Mapping[str, Any] | None = None,
        *,
        ctx: LogContext,
        priority: int | None = None,
        dry_run: bool = False,
        source: str = "",
    ) -> list[RunRecord]:
        """Queue one run per scope, so one scope's failure never stops another's run."""
        spec = self._registry.get_public(task)
        for scope in scopes:  # check them all before queueing any
            self._submitter.check(spec, params or {}, scope=scope, dry_run=dry_run)
        return [
            self.submit(task, params, ctx=ctx, scope=scope, priority=priority, dry_run=dry_run, source=source)
            for scope in scopes
        ]

    def get(self, run_id: str) -> RunRecord:
        return self._store.get(run_id)

    def steps(self, run_id: str) -> list[StepRecord]:
        self._store.get(run_id)  # RunNotFoundError for an unknown run
        return self._store.steps(run_id)

    def queued(self) -> list[RunRecord]:
        return self._store.queue()

    def running(self) -> list[RunRecord]:
        return self._store.running()

    def history(
        self, *, statuses: Collection[RunStatus] = (), task: str | None = None, limit: int = 50
    ) -> list[RunRecord]:
        return self._store.list_runs(statuses=statuses, task=task, limit=limit)

    def cancel(self, run_id: str, *, ctx: LogContext) -> RunRecord:
        record = self._store.request_cancel(run_id)
        what = "Cancelled" if record.status is RunStatus.CANCELLED else "Asked to cancel"
        ctx.child(run_id=run_id, task=record.task).info(f"{what} {record.task}", "task.cancel")
        return record

    def set_priority(self, run_id: str, priority: int, *, ctx: LogContext) -> RunRecord:
        record = self._store.set_priority(run_id, priority)
        ctx.child(run_id=run_id, task=record.task).info(f"Priority set to {priority}", "task.priority")
        return record
