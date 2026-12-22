"""The repo-task task's inputs, and reading them back from a run of it."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from project_action_hub.core.tasking import RunRecord

REPO_TASK = "repo-task"  # the registered task that runs every repository task


class RepoTaskParams(BaseModel):
    """The inputs of the repo-task task: which repository task to run, and its own inputs."""

    model_config = ConfigDict(extra="forbid")

    repo: str = Field(min_length=1)
    task: str = Field(min_length=1)
    inputs: dict[str, Any] = Field(default_factory=dict)


def is_repo_task(run: RunRecord) -> bool:
    """Whether the run is a repository task's."""
    return run.task == REPO_TASK


def repo_task_of(run: RunRecord) -> tuple[str, str] | None:
    """(repository, task) of a repository task's run, else None. A part that wasn't stored is ""."""
    if not is_repo_task(run):
        return None
    return str(run.params.get("repo", "")), str(run.params.get("task", ""))


def repo_inputs_of(run: RunRecord) -> dict[str, Any]:
    """The repository task's own inputs in a run of it."""
    inputs: dict[str, Any] = run.params.get("inputs", {})
    return inputs


def run_title(run: RunRecord) -> str:
    """What the run ran: the repository and its task, or the app's own task with its scope."""
    found = repo_task_of(run)
    if found:
        return " ".join(part or "?" for part in found)
    return f"{run.task} {run.scope}".rstrip()
