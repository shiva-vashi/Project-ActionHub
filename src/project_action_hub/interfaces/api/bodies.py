"""The JSON the API takes and gives: request bodies, and a run or a repository as JSON-ready values."""

import dataclasses
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from project_action_hub import tasks
from project_action_hub.core.tasking import RunRecord, StepRecord


class SubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    scope: str | None = None
    priority: int | None = None
    dry_run: bool = False


class RepoTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inputs: dict[str, Any] = Field(default_factory=dict)
    priority: int | None = None
    dry_run: bool = False


class ScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo: str = Field(min_length=1)
    task: str = Field(min_length=1)
    inputs: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = False
    timing: tasks.Timing
    enabled: bool = True


class ScheduleChange(BaseModel):
    """What to change; anything left out, or null, stays as it is."""

    model_config = ConfigDict(extra="forbid")

    inputs: dict[str, Any] | None = None
    dry_run: bool | None = None
    timing: tasks.Timing | None = None
    enabled: bool | None = None


class PriorityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priority: int


def repo_json(repo: tasks.Repo) -> dict[str, Any]:
    """An onboarded repository and its tasks; a task's `inputs` is its JSON Schema, for building a form."""
    return {
        "name": repo.name,
        "path": str(repo.path),
        "manifest_path": str(repo.manifest_path),
        "onboarded": repo.onboarded,
        "description": repo.description,
        "ok": repo.ok,
        "problems": list(repo.problems),
        "tasks": [dataclasses.asdict(task) for task in repo.tasks],
    }


def run_json(record: RunRecord, steps: list[StepRecord] | None = None) -> dict[str, Any]:
    body = dataclasses.asdict(record)
    if steps is not None:
        body["steps"] = [dataclasses.asdict(step) for step in steps]
    return body
