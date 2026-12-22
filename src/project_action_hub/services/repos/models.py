"""An onboarded repository and its tasks, as its manifest declares them."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from project_action_hub.core.exceptions import UnknownTaskError


@dataclass(frozen=True)
class RetryRule:
    """A task's retry declaration: whether ActionHub may run it again by itself after its command has run and failed.
    `max_attempts` None: tasks.max_attempts applies."""

    safe: bool = False
    max_attempts: int | None = None

    @classmethod
    def of(cls, task: Mapping[str, Any]) -> RetryRule:
        """The rule of a manifest's task. One that declares none isn't safe to run again."""
        retry = task.get("retry", {})
        return cls(safe=bool(retry.get("safe", False)), max_attempts=retry.get("max_attempts"))

    def allows(self, attempt: int) -> bool:
        """Whether attempt number `attempt` may start after an earlier attempt's command ran and failed."""
        return self.safe and (self.max_attempts is None or attempt <= self.max_attempts)


@dataclass(frozen=True)
class RepoTask:
    """One task from a repository's manifest. `inputs` is the manifest's JSON Schema object for the task's inputs;
    `timeout_seconds` is None when the task declares none, so tasks.timeout_seconds applies."""

    name: str
    description: str
    category: str | None
    inputs: Mapping[str, Any]
    exclusive: bool
    supports_dry_run: bool
    prints_only: bool
    timeout_seconds: float | None = None
    retry: RetryRule = RetryRule()

    @property
    def required(self) -> tuple[str, ...]:
        return tuple(self.inputs.get("required", ()))

    @property
    def rules(self) -> tuple[str, ...]:
        """Rules between inputs that the schema can't express, as sentences (inputs.x-rules)."""
        return tuple(self.inputs.get("x-rules", ()))


@dataclass(frozen=True)
class Repo:
    """An onboarded repository. When `problems` isn't empty, its manifest couldn't be used: `manifest` is None and
    `tasks` is empty."""

    name: str
    path: Path
    manifest_path: Path
    onboarded: str
    description: str
    manifest: Mapping[str, Any] | None
    tasks: tuple[RepoTask, ...]
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems

    def task(self, name: str) -> RepoTask:
        """The task `name`. Raises UnknownTaskError when the repository has none by that name."""
        for task in self.tasks:
            if task.name == name:
                return task
        raise UnknownTaskError(f"{self.name} has no task {name!r}")
