"""The `schedules` commands: list, add, edit, pause, resume, delete."""

from collections.abc import Sequence
from typing import Annotated, Any

import typer

from project_action_hub import tasks
from project_action_hub.interfaces.console.options import open_for_reading, options_of
from project_action_hub.interfaces.console.params import parse_params
from project_action_hub.interfaces.console.printing import print_schedule, to_json

ScheduleId = Annotated[int, typer.Argument(help="Schedule ID (see `schedules list`)")]
EveryOption = Annotated[tasks.Every | None, typer.Option(help="How often it runs")]
MinuteOption = Annotated[int | None, typer.Option(help="hourly: the minute of each hour, 0 to 59")]
AtOption = Annotated[str | None, typer.Option(help="daily and weekly: this computer's local time, HH:MM")]
DayOption = Annotated[list[tasks.Day] | None, typer.Option("--day", help="weekly: a day; repeat for more")]


def list_schedules(
    ctx: typer.Context, as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False
) -> None:
    """List the schedules: when each runs next, how its last run went, and any problem."""
    app = open_for_reading(ctx)
    states = tasks.schedules(app)
    if as_json:
        typer.echo(to_json([state.as_dict() for state in states]))
        return
    if not states:
        typer.echo("No schedules")
    for state in states:
        print_schedule(app, state)
    if not tasks.worker_count(app):
        typer.echo(f"No worker is running, so schedules queue nothing. Start one with: {tasks.worker_command(app)}")


def add_schedule(  # noqa: PLR0913, PLR0917 - typer passes one parameter per option
    ctx: typer.Context,
    repo: Annotated[str, typer.Argument(help="Repository name (see `repos`)")],
    task: Annotated[str, typer.Argument(help="The repository's task name (see `repos`)")],
    every: Annotated[tasks.Every, typer.Option(help="How often it runs")],
    minute: MinuteOption = None,
    at: AtOption = None,
    day: DayOption = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="An input as key=value; the value is JSON when it parses")
    ] = None,
    params_json: Annotated[str | None, typer.Option("--params", help="Inputs as a JSON object")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Run the task's dry run: it changes nothing")] = False,
    paused: Annotated[bool, typer.Option("--paused", help="Create it paused")] = False,
) -> None:
    """Schedule an onboarded repository's TASK. The first run is at the next time that comes."""
    timing = tasks.check_timing({"every": every, **_given_times(minute, at, day)})
    values = parse_params(params_json, param or [])
    opts = options_of(ctx)
    app = opts.open()
    state = tasks.create_schedule(
        app, repo, task, values, timing=timing, ctx=opts.log(), dry_run=dry_run, enabled=not paused
    )
    print_schedule(app, state)


def edit_schedule(  # noqa: PLR0913, PLR0917 - typer passes one parameter per option
    ctx: typer.Context,
    schedule_id: ScheduleId,
    every: EveryOption = None,
    minute: MinuteOption = None,
    at: AtOption = None,
    day: DayOption = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="Change one input, as key=value; the others stay")
    ] = None,
    params_json: Annotated[str | None, typer.Option("--params", help="Replace all inputs with a JSON object")] = None,
    dry_run: Annotated[bool | None, typer.Option("--dry-run/--no-dry-run", help="Run the task's dry run")] = None,
) -> None:
    """Change a schedule's times, inputs or dry run; what you leave out stays. It never starts a run at once: the next
    one is at the first time that comes after the change."""
    opts = options_of(ctx)
    app = opts.open()
    old = tasks.get_schedule(app, schedule_id).schedule
    times = _given_times(minute, at, day)
    timing = None
    if every not in (None, old.timing.every):
        timing = tasks.check_timing({"every": every, **times})
    elif times:
        timing = tasks.check_timing({**old.timing.model_dump(), **times})
    inputs = None
    if params_json or param:
        inputs = {**({} if params_json else old.inputs), **parse_params(params_json, param or [])}
    if timing is None and inputs is None and dry_run is None:
        raise typer.BadParameter("say what to change: the times, the inputs or the dry run")
    state = tasks.change_schedule(app, schedule_id, ctx=opts.log(), timing=timing, inputs=inputs, dry_run=dry_run)
    print_schedule(app, state)


def pause_schedule(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Stop a schedule from queueing runs until you resume it. A run it already queued stays."""
    _switch_schedule(ctx, schedule_id, enabled=False)


def resume_schedule(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Let a paused schedule queue runs again, from the next time that comes."""
    _switch_schedule(ctx, schedule_id, enabled=True)


def delete_schedule(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Delete a schedule. Its runs stay."""
    opts = options_of(ctx)
    schedule = tasks.delete_schedule(opts.open(), schedule_id, ctx=opts.log())
    typer.echo(f"Deleted schedule {schedule_id} ({schedule.repo} {schedule.task}, {schedule.timing.describe()})")


def _switch_schedule(ctx: typer.Context, schedule_id: int, *, enabled: bool) -> None:
    opts = options_of(ctx)
    app = opts.open()
    print_schedule(app, tasks.change_schedule(app, schedule_id, ctx=opts.log(), enabled=enabled))


def _given_times(minute: int | None, at: str | None, days: Sequence[tasks.Day] | None) -> dict[str, Any]:
    """The time options that were given, as check_timing() takes them."""
    given = {"minute": minute, "at": at, "days": days or None}
    return {name: value for name, value in given.items() if value is not None}
