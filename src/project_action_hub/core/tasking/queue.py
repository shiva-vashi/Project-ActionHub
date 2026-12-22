"""TaskQueue: what every interface calls to queue, read, cancel and re-prioritise runs.

It checks a request against the task's declaration (inputs, scope, dry run) before anything is stored, so the
console, the API and the web UI refuse the same mistakes with the same messages. An internal task is queued only
through its own call in tasks.py (allow_internal=True), which checks what the declaration can't.
"""

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from project_action_hub.core.config.loader import check_scope
from project_action_hub.core.exceptions import AppError
from project_action_hub.core.logging import LogContext, new_run_id
from project_action_hub.core.tasking.engine import Engine
from project_action_hub.core.tasking.models import RunRecord, RunStatus, StepRecord
from project_action_hub.core.tasking.registry import TaskSpec
from project_action_hub.core.tasking.store import AlongWith


class InvalidRequestError(AppError):
    """The request doesn't fit the task: bad inputs, a missing or unexpected scope, an unsupported dry run."""


class TaskQueue:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def tasks(self) -> list[TaskSpec]:
        """The tasks callers can queue by name: every registered task but the internal ones."""
        return [spec for spec in self.engine.registry.all() if not spec.internal]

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
        lock_key: str = "",
        max_attempts: int | None = None,
        allow_internal: bool = False,
        along_with: AlongWith | None = None,
    ) -> RunRecord:
        """Queue one run of `task`. Raises UnknownTaskError or InvalidRequestError; nothing is stored then.
        Runs with the same `lock_key` never run at once. `max_attempts` overrides the task's and the setting's.
        `along_with` changes other tables in the transaction that stores the run."""
        spec = self.engine.registry.get(task)
        if spec.internal and not allow_internal:
            raise InvalidRequestError(f"{spec.name} can't be queued by name: {spec.help}")
        checked = self.check(spec, params or {}, scope=scope, dry_run=dry_run)
        settings = self.engine.config.settings.tasks
        record = self.engine.store.enqueue(
            run_id=new_run_id(),
            task=spec.name,
            params=checked,
            tracking_id=ctx.tracking_id,
            max_attempts=max_attempts or spec.max_attempts or settings.max_attempts,
            scope=scope or "",
            source=source,
            priority=spec.priority if priority is None else priority,
            exclusive=spec.exclusive,
            lock_key=lock_key,
            dry_run=dry_run,
            along_with=along_with,
        )
        ctx.child(run_id=record.run_id, task=spec.name, scope=record.scope).info(
            f"Queued {spec.name} (priority {record.priority})", "task.queued", source=source
        )
        return record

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
        spec = self.engine.registry.get(task)
        if spec.internal:
            raise InvalidRequestError(f"{spec.name} can't be queued by name: {spec.help}")
        for scope in scopes:  # check them all before queueing any
            self.check(spec, params or {}, scope=scope, dry_run=dry_run)
        return [
            self.submit(task, params, ctx=ctx, scope=scope, priority=priority, dry_run=dry_run, source=source)
            for scope in scopes
        ]

    def check(self, spec: TaskSpec, params: Mapping[str, Any], *, scope: str | None, dry_run: bool) -> dict[str, Any]:
        """The validated inputs as JSON-ready values; InvalidRequestError names what's wrong."""
        if spec.needs_scope and not scope:
            raise InvalidRequestError(f"{spec.name} needs a scope")
        if not spec.needs_scope and scope:
            raise InvalidRequestError(f"{spec.name} doesn't take a scope")
        if scope:
            check_scope(scope)
            scope_file = self.engine.config.config_dir / "scopes" / f"{scope}.json"
            if not scope_file.is_file():
                raise InvalidRequestError(f"No scope {scope!r}: {scope_file} doesn't exist")
        if dry_run and not spec.supports_dry_run:
            raise InvalidRequestError(f"{spec.name} doesn't support a dry run")
        try:
            return spec.params.model_validate(dict(params)).model_dump(mode="json")
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in error['loc']) or 'params'}: {error['msg']}" for error in exc.errors()
            )
            raise InvalidRequestError(f"Invalid inputs for {spec.name}: {problems}") from exc

    def get(self, run_id: str) -> RunRecord:
        return self.engine.store.get(run_id)

    def steps(self, run_id: str) -> list[StepRecord]:
        self.engine.store.get(run_id)  # RunNotFoundError for an unknown run
        return self.engine.store.steps(run_id)

    def queued(self) -> list[RunRecord]:
        return self.engine.store.queue()

    def running(self) -> list[RunRecord]:
        return self.engine.store.running()

    def history(
        self, *, statuses: Collection[RunStatus] = (), task: str | None = None, limit: int = 50
    ) -> list[RunRecord]:
        return self.engine.store.list_runs(statuses=statuses, task=task, limit=limit)

    def cancel(self, run_id: str, *, ctx: LogContext) -> RunRecord:
        record = self.engine.store.request_cancel(run_id)
        what = "Cancelled" if record.status is RunStatus.CANCELLED else "Asked to cancel"
        ctx.child(run_id=run_id, task=record.task).info(f"{what} {record.task}", "task.cancel")
        return record

    def set_priority(self, run_id: str, priority: int, *, ctx: LogContext) -> RunRecord:
        record = self.engine.store.set_priority(run_id, priority)
        ctx.child(run_id=run_id, task=record.task).info(f"Priority set to {priority}", "task.priority")
        return record
