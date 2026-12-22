"""The task registry: every task any interface can queue, and the schema changes of the features behind them.

Declare a task with @REGISTRY.task(...): its name, its inputs (a pydantic model) and how it runs. The function only
wires services to an ops feature; the work itself lives in ops/.

open_app() and run_claimed() read declarations.REGISTRY when they're called, so a test replaces it here.
"""

from typing import Any

from project_action_hub.bootstrap import build_repo_run_tools
from project_action_hub.core.db import MigrationSource
from project_action_hub.core.tasking import TaskContext, TaskRegistry
from project_action_hub.ops import repo_tasks, schedules
from project_action_hub.ops.repo_tasks import REPO_TASK, RepoTaskParams, run_repo_task

REGISTRY = TaskRegistry()

# Schema changes of features that keep their own tables, applied after the core's when the engine opens:
#     MigrationSource("<feature>", files("project_action_hub.ops.<feature>") / "migrations")
MIGRATIONS: tuple[MigrationSource, ...] = (repo_tasks.MIGRATIONS, schedules.MIGRATIONS)


# One task runs every onboarded repository's tasks: the registry is fixed when a process starts, while the catalog
# changes on reload. Its own timeout is off (0): the run enforces the repository task's timeout itself, so it can stop
# the repository's command along with its own process, and so the worker, which would retry it, never times it out.
@REGISTRY.task(
    REPO_TASK,
    params=RepoTaskParams,
    help="Run a task of an onboarded repository: queue it with run-repo, the web UI's task forms, or the API's"
    " POST /repos/<repo>/tasks/<task>",
    supports_dry_run=True,
    timeout_seconds=0,
    internal=True,
)
def repo_task(ctx: TaskContext, params: RepoTaskParams) -> dict[str, Any]:
    return run_repo_task(ctx, params, build_repo_run_tools(ctx, params.repo))
