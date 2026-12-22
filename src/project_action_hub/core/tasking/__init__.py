"""Task engine: the registry, the SQLite queue, lock slots, the run executor and the worker's dispatcher."""

from project_action_hub.core.tasking.alerts import AlertOutbox, RunAlert
from project_action_hub.core.tasking.context import RunTracker, Step, TaskContext, run_steps
from project_action_hub.core.tasking.dispatcher import Dispatcher
from project_action_hub.core.tasking.engine import Engine, open_engine, scope_loader
from project_action_hub.core.tasking.executor import (
    EXIT_BUSY,
    EXIT_CANCELLED,
    EXIT_CRASHED,
    EXIT_FAILED,
    EXIT_OK,
    execute_run,
)
from project_action_hub.core.tasking.launcher import Launcher, RunProcess, SubprocessLauncher
from project_action_hub.core.tasking.models import RunRecord, RunStatus, StepRecord, StepStatus
from project_action_hub.core.tasking.orphans import reconcile_orphans
from project_action_hub.core.tasking.queue import TaskQueue
from project_action_hub.core.tasking.registry import NoParams, TaskRegistry, TaskSpec
from project_action_hub.core.tasking.store import AlongWith
from project_action_hub.core.tasking.submission import RunSubmitter

__all__ = [
    "EXIT_BUSY",
    "EXIT_CANCELLED",
    "EXIT_CRASHED",
    "EXIT_FAILED",
    "EXIT_OK",
    "AlertOutbox",
    "AlongWith",
    "Dispatcher",
    "Engine",
    "Launcher",
    "NoParams",
    "RunAlert",
    "RunProcess",
    "RunRecord",
    "RunStatus",
    "RunSubmitter",
    "RunTracker",
    "Step",
    "StepRecord",
    "StepStatus",
    "SubprocessLauncher",
    "TaskContext",
    "TaskQueue",
    "TaskRegistry",
    "TaskSpec",
    "execute_run",
    "open_engine",
    "reconcile_orphans",
    "run_steps",
    "scope_loader",
]
