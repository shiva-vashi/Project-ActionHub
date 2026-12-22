"""Schedules: when the worker queues a run of a repository's task by itself, and queueing the ones that are due."""

from importlib.resources import files

from project_action_hub.core.db import MigrationSource
from project_action_hub.ops.schedules.queueing import CATCH_UP, ScheduleQueuer
from project_action_hub.ops.schedules.store import Schedule, ScheduleStore, Skip, SkipKind
from project_action_hub.ops.schedules.timing import Day, Every, Timing, timing_fields, timing_label

MIGRATIONS = MigrationSource("schedules", files("project_action_hub.ops.schedules").joinpath("migrations"))

__all__ = [
    "CATCH_UP",
    "MIGRATIONS",
    "Day",
    "Every",
    "Schedule",
    "ScheduleQueuer",
    "ScheduleStore",
    "Skip",
    "SkipKind",
    "Timing",
    "timing_fields",
    "timing_label",
]
