"""RunSubmitter: checks a request against its task's declaration (inputs, scope, dry run), then stores the run.

It queues any registered task, the internal ones too, and takes options no caller outside the app may choose (a lock
key, the number of attempts, other changes to store with the run). So only tasks/ has one. An interface gets a
TaskQueue, which refuses internal tasks; the call in tasks/ that queues one first checks what its declaration can't.
"""

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from project_action_hub.core.config.loader import scope_file
from project_action_hub.core.exceptions import InvalidRequestError
from project_action_hub.core.logging import LogContext, new_run_id
from project_action_hub.core.tasking.engine import Engine
from project_action_hub.core.tasking.models import RunRecord
from project_action_hub.core.tasking.registry import TaskSpec
from project_action_hub.core.tasking.store import AlongWith


class RunSubmitter:
    def __init__(self, engine: Engine) -> None:
        self._registry, self._store = engine.registry, engine.store
        self._config, self._clock = engine.config, engine.clock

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
        along_with: AlongWith | None = None,
    ) -> RunRecord:
        """Queue one run of `task`. Raises UnknownTaskError or InvalidRequestError; nothing is stored then.
        Runs with the same `lock_key` never run at once. `max_attempts` overrides the task's and the setting's.
        `along_with` changes other tables in the transaction that stores the run."""
        spec = self._registry.get(task)
        checked = self.check(spec, params or {}, scope=scope, dry_run=dry_run)
        settings = self._config.settings.tasks
        record = self._store.enqueue(
            run_id=new_run_id(self._clock.now()),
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

    def check(self, spec: TaskSpec, params: Mapping[str, Any], *, scope: str | None, dry_run: bool) -> dict[str, Any]:
        """The validated inputs as JSON-ready values; InvalidRequestError names what's wrong."""
        if spec.needs_scope and not scope:
            raise InvalidRequestError(f"{spec.name} needs a scope")
        if not spec.needs_scope and scope:
            raise InvalidRequestError(f"{spec.name} doesn't take a scope")
        if scope:
            path = scope_file(self._config.config_dir, scope)
            if not path.is_file():
                raise InvalidRequestError(f"No scope {scope!r}: {path} doesn't exist")
        if dry_run and not spec.supports_dry_run:
            raise InvalidRequestError(f"{spec.name} doesn't support a dry run")
        try:
            return spec.params.model_validate(dict(params)).model_dump(mode="json")
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in error['loc']) or 'params'}: {error['msg']}" for error in exc.errors()
            )
            raise InvalidRequestError(f"Invalid inputs for {spec.name}: {problems}") from exc
