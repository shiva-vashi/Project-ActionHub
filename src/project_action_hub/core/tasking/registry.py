"""The task registry: every task the app can queue, declared once with its inputs and how it runs.

    TASKS = TaskRegistry()

    class ImportParams(BaseModel):
        source: str

    @TASKS.task("import-orders", params=ImportParams, help="Import orders from a file")
    def import_orders(ctx: TaskContext, params: ImportParams) -> dict[str, int]:
        ...

Every interface validates its input against the task's `params` model, so the console, the API and the web UI
accept exactly the same inputs.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from project_action_hub.core.exceptions import InvalidRequestError, UnknownTaskError
from project_action_hub.core.tasking.context import TaskContext

type TaskFunction = Callable[[TaskContext, Any], object]


class NoParams(BaseModel):
    """For tasks that take no input."""

    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class TaskSpec:
    name: str
    run: TaskFunction
    params: type[BaseModel]
    help: str
    needs_scope: bool = False  # the run needs a scope (its configs/scopes/<scope>.json applies)
    exclusive: bool = False  # takes every lock slot: nothing else runs beside it
    supports_dry_run: bool = False  # honours dry_run: does nothing that changes state
    priority: int = 0  # default priority when the caller gives none
    max_attempts: int | None = None  # overrides tasks.max_attempts
    timeout_seconds: float | None = None  # overrides tasks.timeout_seconds
    internal: bool = False  # queued only through its own call in tasks/: not listed, and refused by name


class TaskRegistry:
    def __init__(self) -> None:
        self._tasks: dict[str, TaskSpec] = {}

    def task(  # noqa: PLR0913 - every option is a keyword with a default
        self,
        name: str,
        *,
        params: type[BaseModel] = NoParams,
        help: str,  # the task's description
        needs_scope: bool = False,
        exclusive: bool = False,
        supports_dry_run: bool = False,
        priority: int = 0,
        max_attempts: int | None = None,
        timeout_seconds: float | None = None,
        internal: bool = False,
    ) -> Callable[[TaskFunction], TaskFunction]:
        """Register the decorated function as the task `name`."""

        def register(run: TaskFunction) -> TaskFunction:
            self.add(
                TaskSpec(
                    name=name,
                    run=run,
                    params=params,
                    help=help,
                    needs_scope=needs_scope,
                    exclusive=exclusive,
                    supports_dry_run=supports_dry_run,
                    priority=priority,
                    max_attempts=max_attempts,
                    timeout_seconds=timeout_seconds,
                    internal=internal,
                )
            )
            return run

        return register

    def add(self, spec: TaskSpec) -> None:
        if spec.name in self._tasks:
            raise ValueError(f"Task {spec.name!r} is already registered")
        self._tasks[spec.name] = spec

    def get(self, name: str) -> TaskSpec:
        try:
            return self._tasks[name]
        except KeyError:
            raise UnknownTaskError(
                f"No task {name!r}; registered: {', '.join(sorted(self._tasks)) or 'none'}"
            ) from None

    def find(self, name: str) -> TaskSpec | None:
        return self._tasks.get(name)

    def all(self) -> list[TaskSpec]:
        return [self._tasks[name] for name in sorted(self._tasks)]

    def public(self) -> list[TaskSpec]:
        """The tasks callers can queue by name: every one but the internal ones."""
        return [spec for spec in self.all() if not spec.internal]

    def get_public(self, name: str) -> TaskSpec:
        """The task to queue by name. Raises UnknownTaskError, or InvalidRequestError for an internal one."""
        spec = self.get(name)
        if spec.internal:
            raise InvalidRequestError(f"{spec.name} can't be queued by name: {spec.help}")
        return spec
