"""Repository tasks: running a task of an onboarded repository through its command line, and its progress."""

from importlib.resources import files

from project_action_hub.core.db import MigrationSource
from project_action_hub.ops.repo_tasks.output import OutputStream, output_tail, output_text
from project_action_hub.ops.repo_tasks.runner import (
    RepoRunError,
    RepoRunTools,
    RepoTaskParams,
    outcome_of,
    repo_environment,
    run_repo_task,
)
from project_action_hub.ops.repo_tasks.store import REPO_TASK, RepoRunItem, RepoRunLog, RepoRunProgress, RepoRunStore

MIGRATIONS = MigrationSource("repo_tasks", files("project_action_hub.ops.repo_tasks").joinpath("migrations"))

__all__ = [
    "MIGRATIONS",
    "REPO_TASK",
    "OutputStream",
    "RepoRunError",
    "RepoRunItem",
    "RepoRunLog",
    "RepoRunProgress",
    "RepoRunStore",
    "RepoRunTools",
    "RepoTaskParams",
    "outcome_of",
    "output_tail",
    "output_text",
    "repo_environment",
    "run_repo_task",
]
