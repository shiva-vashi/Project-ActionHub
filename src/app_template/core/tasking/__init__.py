"""Task engine: the registry, the SQLite queue, lock slots, the run executor and the worker's dispatcher."""

from app_template.core.tasking.context import Step, TaskContext, run_steps
from app_template.core.tasking.dispatcher import Dispatcher, Launcher, RunProcess, SubprocessLauncher
from app_template.core.tasking.engine import Engine, open_engine
from app_template.core.tasking.executor import (
    EXIT_BUSY,
    EXIT_CANCELLED,
    EXIT_CRASHED,
    EXIT_FAILED,
    EXIT_OK,
    execute_run,
)
from app_template.core.tasking.models import RunRecord, RunStatus, StepRecord, StepStatus
from app_template.core.tasking.queue import InvalidRequestError, TaskQueue
from app_template.core.tasking.registry import NoParams, TaskRegistry, TaskSpec

__all__ = [
    "EXIT_BUSY",
    "EXIT_CANCELLED",
    "EXIT_CRASHED",
    "EXIT_FAILED",
    "EXIT_OK",
    "Dispatcher",
    "Engine",
    "InvalidRequestError",
    "Launcher",
    "NoParams",
    "RunProcess",
    "RunRecord",
    "RunStatus",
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
    "run_steps",
]
