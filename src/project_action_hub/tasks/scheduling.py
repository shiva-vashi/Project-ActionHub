"""Schedules: when a repository's task runs, managing them, and what the worker queues their runs with."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from project_action_hub.bootstrap import build_repo_catalog, build_schedule_store
from project_action_hub.core.exceptions import AppError, InvalidRequestError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import AlongWith, RunRecord
from project_action_hub.ops.schedules import Schedule, ScheduleQueuer, Timing
from project_action_hub.tasks.app import App
from project_action_hub.tasks.repo_tasks import check_repo_task, queue_repo_task

SCHEDULE_SOURCE = "schedule:"  # the source of a run a schedule queued: this and the schedule's ID


@dataclass(frozen=True)
class ScheduleState:
    """A schedule, and why it can't queue a run as the repositories were last read; "" when it can."""

    schedule: Schedule
    problem: str

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready values, the same for the console and the API. `when` says the times in words."""
        return {
            **asdict(self.schedule),
            "timing": self.schedule.timing.model_dump(mode="json"),
            "when": self.schedule.timing.describe(),
            "enabled": self.schedule.enabled,
            "problem": self.problem,
        }


def check_timing(values: Mapping[str, Any]) -> Timing:
    """When a schedule runs: `every` (hourly, daily or weekly) with its `minute`, `at` or `days`. Raises
    InvalidRequestError naming what's wrong."""
    try:
        return Timing.model_validate(dict(values))
    except ValidationError as exc:
        messages = [(error["loc"], error["msg"].removeprefix("Value error, ")) for error in exc.errors()]
        problems = "; ".join(f"{'.'.join(map(str, where))}: {what}" if where else what for where, what in messages)
        raise InvalidRequestError(f"Invalid times: {problems}") from exc


def create_schedule(  # noqa: PLR0913 - one keyword per schedule option
    app: App,
    repo: str,
    task: str,
    inputs: Mapping[str, Any] | None = None,
    *,
    timing: Timing,
    ctx: LogContext,
    dry_run: bool = False,
    enabled: bool = True,
) -> ScheduleState:
    """Have the worker queue runs of the repository `repo`'s task `task` at the times of `timing`, the first one after
    now. The request is checked, and refused, as queue_repo_task() does."""
    values = dict(inputs or {})
    check_repo_task(app, repo, task, values, dry_run=dry_run)
    schedule = build_schedule_store(app.config, clock=app.engine.clock).create(
        repo=repo, task=task, inputs=values, dry_run=dry_run, timing=timing, enabled=enabled
    )
    ctx.info(f"Created schedule {schedule.schedule_id}: {repo} {task}, {timing.describe()}", "schedule.created")
    return ScheduleState(schedule, "")


def schedules(app: App) -> list[ScheduleState]:
    """Every schedule, by repository and task."""
    return [_state(app, schedule) for schedule in build_schedule_store(app.config, clock=app.engine.clock).all()]


def get_schedule(app: App, schedule_id: int) -> ScheduleState:
    """Raises ScheduleNotFoundError."""
    return _state(app, build_schedule_store(app.config, clock=app.engine.clock).get(schedule_id))


def change_schedule(  # noqa: PLR0913 - one keyword per schedule option
    app: App,
    schedule_id: int,
    *,
    ctx: LogContext,
    inputs: Mapping[str, Any] | None = None,
    dry_run: bool | None = None,
    timing: Timing | None = None,
    enabled: bool | None = None,
) -> ScheduleState:
    """Change what's given; `enabled` pauses or resumes it. Its next run is then the first one due after now, so no
    change ever starts a run at once. New inputs or a new dry-run setting are checked as queue_repo_task() does; one
    that can't run any more can still be paused, resumed or given other times. Raises ScheduleNotFoundError too."""
    store = build_schedule_store(app.config, clock=app.engine.clock)
    if inputs is not None or dry_run is not None:
        old = store.get(schedule_id)
        check_repo_task(
            app,
            old.repo,
            old.task,
            old.inputs if inputs is None else inputs,
            dry_run=old.dry_run if dry_run is None else dry_run,
        )
    schedule = store.update(schedule_id, inputs=inputs, dry_run=dry_run, timing=timing, enabled=enabled)
    state = "on" if schedule.enabled else "paused"
    ctx.info(f"Changed schedule {schedule_id}: {schedule.timing.describe()}, {state}", "schedule.changed")
    return _state(app, schedule)


def delete_schedule(app: App, schedule_id: int, *, ctx: LogContext) -> Schedule:
    """Delete the schedule; its runs stay. Raises ScheduleNotFoundError."""
    schedule = build_schedule_store(app.config, clock=app.engine.clock).delete(schedule_id)
    ctx.info(f"Deleted schedule {schedule_id}: {schedule.repo} {schedule.task}", "schedule.deleted")
    return schedule


def schedule_of(run: RunRecord) -> int | None:
    """The ID of the schedule that queued the run, which may be deleted by now; None when something else did."""
    number = run.source.removeprefix(SCHEDULE_SOURCE)
    return int(number) if number != run.source and number.isdecimal() else None


def current_time(app: App) -> datetime:
    """Now, in this machine's local time, as schedules use it."""
    clock = app.engine.clock
    return clock.local(clock.now())


def local_time(app: App, moment: str) -> datetime:
    """A stored time in this machine's local time, as schedules use it."""
    return app.engine.clock.local(datetime.fromisoformat(moment))


def _state(app: App, schedule: Schedule) -> ScheduleState:
    try:
        check_repo_task(app, schedule.repo, schedule.task, schedule.inputs, dry_run=schedule.dry_run)
    except AppError as exc:
        return ScheduleState(schedule, str(exc))
    return ScheduleState(schedule, "")


def build_schedule_queuer(app: App, ctx: LogContext) -> ScheduleQueuer:
    """What the worker queues the due schedules' runs with. It reads the repositories again first, in a catalog of its
    own, so a manifest changed since the worker started counts."""
    own = replace(app, repos=build_repo_catalog(app.config, clock=app.engine.clock))

    def queue(schedule: Schedule, log: LogContext, along_with: AlongWith) -> RunRecord:
        return queue_repo_task(
            own,
            schedule.repo,
            schedule.task,
            schedule.inputs,
            ctx=log,
            dry_run=schedule.dry_run,
            source=f"{SCHEDULE_SOURCE}{schedule.schedule_id}",
            along_with=along_with,
        )

    return ScheduleQueuer(
        store=build_schedule_store(app.config, clock=app.engine.clock), refresh=own.repos.reload, queue=queue, log=ctx
    )
