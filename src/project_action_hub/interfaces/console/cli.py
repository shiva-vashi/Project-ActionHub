"""The command line: queue, run, schedule and cancel tasks, run the worker, show the config, test alerts, back up the
database.

Every command only parses its options and calls tasks.py. Errors the app knows (bad inputs, an unknown run) print one
line on stderr and exit 1; `run --now` and `run --wait` exit with the run's code (see EXIT_* in core.tasking).
"""

import dataclasses
import io
import json
import shlex
import signal
import subprocess
import sys
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer

from project_action_hub import tasks
from project_action_hub.core.exceptions import AppError
from project_action_hub.core.logging import LogContext, accept_tracking_id, shutdown_logging
from project_action_hub.core.tasking import (
    EXIT_BUSY,
    EXIT_CANCELLED,
    EXIT_FAILED,
    EXIT_OK,
    RunRecord,
    RunStatus,
    StepRecord,
)

PROG_NAME = "project-action-hub"
SOURCE = "console"
QUIET = "WARNING"  # console level for commands whose output is their result
SHOW_LOG_LINES = 20  # a repository task run's latest log lines that `show` prints
TAIL_BYTES = 8 * 1024 * 1024  # `output --tail` reads at most this much of the file's end

cli = typer.Typer(name=PROG_NAME, no_args_is_help=True, add_completion=False, help=__doc__.split("\n\n")[0])
config_cli = typer.Typer(no_args_is_help=True, help="Show the config.")
db_cli = typer.Typer(no_args_is_help=True, help="Database maintenance.")
alerts_cli = typer.Typer(no_args_is_help=True, help="Alerts about runs that ended.")
schedules_cli = typer.Typer(no_args_is_help=True, help="Have the worker queue runs of repositories' tasks by itself.")
cli.add_typer(schedules_cli, name="schedules")
cli.add_typer(alerts_cli, name="alerts")
cli.add_typer(config_cli, name="config")
cli.add_typer(db_cli, name="db")


@dataclass(frozen=True)
class Options:
    environment: str | None
    config_dir: Path | None
    tracking_id: str | None

    def open(self, *, console_level: str | None = QUIET) -> tasks.App:
        return tasks.open_app(config_dir=self.config_dir, environment=self.environment, console_level=console_level)

    def log(self) -> LogContext:
        return LogContext.start(self.tracking_id)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code."""
    try:
        result = cli(args=list(argv) if argv is not None else None, prog_name=PROG_NAME, standalone_mode=False)
    except typer.TyperException as exc:  # usage errors: bad options, missing arguments
        show = getattr(exc, "show", None)
        if callable(show):
            show()
        else:  # pragma: no cover - every typer usage error can show itself
            typer.echo(f"Error: {exc.format_message()}", err=True)
        return exc.exit_code
    except typer.Exit as exc:
        return exc.exit_code
    except typer.Abort:
        typer.echo("Aborted", err=True)
        return EXIT_FAILED
    except AppError as exc:
        typer.echo(f"Error: {exc}", err=True)
        return EXIT_FAILED
    finally:
        shutdown_logging()
    return result if isinstance(result, int) else EXIT_OK


@cli.callback()
def options(
    ctx: typer.Context,
    env: Annotated[str | None, typer.Option("--env", help="dev, stage or prod (default: APP_ENV, else dev)")] = None,
    config_dir: Annotated[
        Path | None, typer.Option("--config-dir", help="Config folder (default: APP_CONFIG_DIR, else ./configs)")
    ] = None,
    tracking_id: Annotated[
        str | None, typer.Option("--tracking-id", help="Tracking ID to log under (default: a new one)")
    ] = None,
) -> None:
    if tracking_id is not None and accept_tracking_id(tracking_id) is None:
        raise typer.BadParameter("use up to 128 letters, digits and . _ : -", param_hint="--tracking-id")
    ctx.obj = Options(environment=env, config_dir=config_dir, tracking_id=tracking_id)


def _options(ctx: typer.Context) -> Options:
    assert isinstance(ctx.obj, Options)  # noqa: S101 - set by the callback before any command
    return ctx.obj


def _open_for_reading(ctx: typer.Context) -> tasks.App:
    """The app for a command that shows runs: any that died with its worker is recorded as abandoned first."""
    opts = _options(ctx)
    app = opts.open()
    tasks.record_dead_runs(app, opts.log())
    return app


# Tasks and runs


@cli.command("tasks")
def list_tasks() -> None:
    """List the tasks that can be queued."""
    for spec in tasks.REGISTRY.all():
        if spec.internal:
            continue
        flags = [
            flag
            for flag, on in (
                ("scope", spec.needs_scope),
                ("exclusive", spec.exclusive),
                ("dry-run", spec.supports_dry_run),
            )
            if on
        ]
        inputs = ", ".join(spec.params.model_fields) or "none"
        typer.echo(f"{spec.name:<20} {spec.help}")
        typer.echo(f"{'':<20} inputs: {inputs}" + (f"; {', '.join(flags)}" if flags else ""))


@cli.command("repos")
def list_repos(ctx: typer.Context, as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False) -> int:
    """List the onboarded repositories and their tasks. Exits 1 when a repository's manifest can't be used."""
    repos = _options(ctx).open().repos.repos()
    if as_json:
        typer.echo(_json([dataclasses.asdict(repo) for repo in repos]))
    else:
        for repo in repos:
            typer.echo(f"{repo.name}  ({repo.path})")
            typer.echo(f"  {repo.description}" if repo.ok else "  manifest can't be used:")
            for problem in repo.problems:
                typer.echo(f"    {problem}")
            for task in repo.tasks:
                typer.echo(f"  {task.name:<24} {task.description}")
    return EXIT_OK if all(repo.ok for repo in repos) else EXIT_FAILED


@cli.command("run")
def run(  # noqa: PLR0913, PLR0917 - typer passes one parameter per option
    ctx: typer.Context,
    task: Annotated[str, typer.Argument(help="Task name (see `tasks`)")],
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="An input as key=value; the value is JSON when it parses")
    ] = None,
    params_json: Annotated[str | None, typer.Option("--params", help="Inputs as a JSON object")] = None,
    scope: Annotated[
        list[str] | None, typer.Option("--scope", help="Scope to run for; repeat for one run each")
    ] = None,
    priority: Annotated[int | None, typer.Option(help="Higher runs first (default: the task's)")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Run without making changes")] = False,
    now: Annotated[bool, typer.Option("--now", help="Run it in this process now instead of by a worker")] = False,
    wait: Annotated[bool, typer.Option("--wait", help="Wait for a worker to finish it")] = False,
    timeout: Annotated[float | None, typer.Option(help="With --wait: stop waiting after this many seconds")] = None,
) -> int:
    """Queue a run of TASK (one per --scope); with --now or --wait, also see it through."""
    if now and wait:
        raise typer.BadParameter("choose --now or --wait, not both")
    values = parse_params(params_json, param or [])
    opts = _options(ctx)
    app = opts.open(console_level=None if now else QUIET)
    log = opts.log()
    scopes = scope or []
    if len(scopes) > 1:
        runs = app.queue.submit_each(task, scopes, values, ctx=log, priority=priority, dry_run=dry_run, source=SOURCE)
    else:
        runs = [
            app.queue.submit(
                task,
                values,
                ctx=log,
                scope=scopes[0] if scopes else None,
                priority=priority,
                dry_run=dry_run,
                source=SOURCE,
            )
        ]
    for record in runs:
        typer.echo(f"Queued {record.run_id} ({record.task}{f' scope={record.scope}' if record.scope else ''})")
    if not (now or wait):
        return EXIT_OK
    codes = [_see_through(app, record.run_id, now=now, timeout=timeout) for record in runs]
    return max(codes)


@cli.command("run-repo")
def run_repo(  # noqa: PLR0913, PLR0917 - typer passes one parameter per option
    ctx: typer.Context,
    repo: Annotated[str, typer.Argument(help="Repository name (see `repos`)")],
    task: Annotated[str, typer.Argument(help="The repository's task name (see `repos`)")],
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="An input as key=value; the value is JSON when it parses")
    ] = None,
    params_json: Annotated[str | None, typer.Option("--params", help="Inputs as a JSON object")] = None,
    priority: Annotated[int | None, typer.Option(help="Higher runs first (default: 0)")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Run the task's dry run: it changes nothing")] = False,
    now: Annotated[bool, typer.Option("--now", help="Run it in this process now instead of by a worker")] = False,
    wait: Annotated[bool, typer.Option("--wait", help="Wait for a worker to finish it")] = False,
    timeout: Annotated[float | None, typer.Option(help="With --wait: stop waiting after this many seconds")] = None,
) -> int:
    """Queue a run of an onboarded repository's TASK; with --now or --wait, also see it through."""
    if now and wait:
        raise typer.BadParameter("choose --now or --wait, not both")
    values = parse_params(params_json, param or [])
    opts = _options(ctx)
    app = opts.open(console_level=None if now else QUIET)
    record = tasks.queue_repo_task(
        app, repo, task, values, ctx=opts.log(), priority=priority, dry_run=dry_run, source=SOURCE
    )
    typer.echo(f"Queued {record.run_id} ({repo} {task})")
    if not (now or wait):
        return EXIT_OK
    code = _see_through(app, record.run_id, now=now, timeout=timeout)
    progress = tasks.repo_progress(app, record.run_id, log_limit=0)
    if progress is not None:
        typer.echo(f"progress: {progress.describe()}")
    return code


def _see_through(app: tasks.App, run_id: str, *, now: bool, timeout: float | None) -> int:
    if now:
        code = tasks.run_here(app, run_id)
        if code == EXIT_BUSY:
            typer.echo(
                f"{run_id}: busy (no free lock slots, or another exclusive run of the repository is running);"
                " it stays queued for a worker"
            )
            return code
        record = app.engine.store.get(run_id)
    else:
        record = tasks.wait_for(app, run_id, timeout=timeout)
        if not record.finished:
            typer.echo(f"{run_id}: still {record.status} after {timeout:g} s")
            return EXIT_BUSY
        code = exit_code_of(record)
    typer.echo(record.describe())
    if record.result is not None:
        typer.echo(f"result: {json.dumps(record.result)}")
    return code


def exit_code_of(record: RunRecord) -> int:
    return {
        RunStatus.SUCCEEDED: EXIT_OK,
        RunStatus.FAILED: EXIT_FAILED,
        RunStatus.CANCELLED: EXIT_CANCELLED,
    }.get(record.status, EXIT_BUSY)


def parse_params(params_json: str | None, pairs: Sequence[str]) -> dict[str, Any]:
    """--params as a JSON object, then each key=value on top; a value that isn't JSON is taken as a string."""
    values: dict[str, Any] = {}
    if params_json:
        try:
            loaded = json.loads(params_json)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter(f"not JSON: {exc}", param_hint="--params") from exc
        if not isinstance(loaded, dict):
            raise typer.BadParameter("must be a JSON object", param_hint="--params")
        values.update(loaded)
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise typer.BadParameter(f"{pair!r} isn't key=value", param_hint="--param")
        try:
            values[key] = json.loads(raw)
        except json.JSONDecodeError:
            values[key] = raw
    return values


@cli.command("runs")
def runs(
    ctx: typer.Context,
    status: Annotated[RunStatus | None, typer.Option(help="Only runs with this status")] = None,
    task: Annotated[str | None, typer.Option(help="Only runs of this task")] = None,
    limit: Annotated[int, typer.Option(min=1, help="At most this many, newest first")] = 20,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
) -> None:
    """List recent runs."""
    app = _open_for_reading(ctx)
    statuses = [status] if status else []
    _print_runs(app.queue.history(statuses=statuses, task=task, limit=limit), as_json=as_json)


@cli.command("queue")
def queue(ctx: typer.Context, as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False) -> None:
    """List running runs, then queued runs in the order they will start, and whether a worker is running."""
    app = _open_for_reading(ctx)
    _print_runs([*app.queue.running(), *app.queue.queued()], as_json=as_json)
    if not as_json:
        workers = tasks.worker_count(app)
        typer.echo(
            f"Workers running: {workers}"
            if workers
            else f"No worker is running, so queued runs don't start. Start one with: {tasks.worker_command(app)}"
        )


@cli.command("show")
def show(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="Run ID")],
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
) -> None:
    """Show one run and its steps, and for a repository task, how far it got."""
    app = _open_for_reading(ctx)
    record = app.queue.get(run_id)
    steps = app.queue.steps(run_id)
    progress = tasks.repo_progress(app, run_id)
    if as_json:
        typer.echo(
            _json(
                {
                    **dataclasses.asdict(record),
                    "steps": [dataclasses.asdict(s) for s in steps],
                    "progress": None if progress is None else dataclasses.asdict(progress),
                }
            )
        )
        return
    typer.echo(record.describe())
    for label, value in (
        ("tracking", record.tracking_id),
        ("source", record.source),
        ("inputs", json.dumps(record.params)),
        ("created", record.created_at),
        ("started", record.started_at),
        ("finished", record.finished_at),
        ("worker", record.worker_id),
        ("result", None if record.result is None else json.dumps(record.result)),
    ):
        if value:
            typer.echo(f"  {label:<9} {value}")
    for step in steps:
        typer.echo(f"  step {_step_line(step)}")
    if progress is not None:
        _print_progress(progress)


@cli.command("output")
def output(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="Run ID")],
    stderr: Annotated[bool, typer.Option("--stderr", help="Its standard error instead of its standard output")] = False,
    tail: Annotated[int | None, typer.Option(min=1, help="Only the last N lines (default: everything)")] = None,
) -> None:
    """Print what a repository task run's command printed so far."""
    app = _options(ctx).open()
    record = app.queue.get(run_id)
    stream = tasks.OutputStream.STDERR if stderr else tasks.OutputStream.STDOUT
    if tail is None:
        _print_text(tasks.repo_output_text(app, record, stream))
    else:
        end = tasks.repo_output_tail(app, record, stream, max_lines=tail, max_bytes=TAIL_BYTES)
        if end.size:
            typer.echo(terminal_text(end.text))


def _print_text(chunks: Iterable[str]) -> None:
    """Print a program's output, ending in a line break."""
    newlines = io.IncrementalNewlineDecoder(None, translate=True)  # the terminal's own line breaks are added again
    ended = True
    for chunk in chunks:
        text = newlines.decode(chunk)
        if text:
            typer.echo(terminal_text(text), nl=False)
            ended = text.endswith("\n")
    if not ended or newlines.decode("", final=True):  # a last \r is held back until here
        typer.echo()


def terminal_text(text: str) -> str:
    """`text` with each character the terminal's encoding (cp1252 for a redirected command on Windows) doesn't have as
    its escape, such as \\u2713, so printing it can't fail."""
    encoding = sys.stdout.encoding or "utf-8"
    return text.encode(encoding, "backslashreplace").decode(encoding)


def command_line(argv: Sequence[str], *, windows: bool | None = None) -> str:
    """`argv` quoted as this platform's shell reads it back: Windows rules on Windows, POSIX rules elsewhere."""
    if sys.platform == "win32" if windows is None else windows:
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def _print_progress(progress: tasks.RepoRunProgress) -> None:
    outcome = f" outcome={progress.outcome} exit={progress.exit_code}" if progress.outcome else ""
    typer.echo(f"  repo      {progress.repo} {progress.task} (attempt {progress.attempt}){outcome}")
    typer.echo(f"  command   {command_line(progress.argv)}")
    typer.echo(f"  progress  {progress.describe()}")
    for item in progress.items:
        error = f": {item.error_message}" if item.error_message else ""
        typer.echo(f"  item {item.status:<9} {item.name} ({item.item_id}){error}")
    for log in progress.logs[-SHOW_LOG_LINES:]:
        typer.echo(f"  log  {log.time} {log.level.upper():<7} {log.message}")


def _step_line(step: StepRecord) -> str:
    duration = "" if step.duration_ms is None else f" {step.duration_ms:g} ms"
    error = f" [{step.error_code}] {step.error_message or ''}" if step.error_code else ""
    return f"{step.seq} {step.name} {step.status}{duration} (attempt {step.attempt}){error}"


@cli.command("cancel")
def cancel(ctx: typer.Context, run_id: Annotated[str, typer.Argument(help="Run ID")]) -> None:
    """Cancel a queued run, or ask a running one to stop at its next step."""
    opts = _options(ctx)
    record = opts.open().queue.cancel(run_id, ctx=opts.log())
    if record.status is RunStatus.RUNNING:
        typer.echo(f"{run_id}: asked to cancel; it stops at its next step")
    else:
        typer.echo(record.describe())


@cli.command("priority")
def priority(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="Run ID")],
    value: Annotated[int, typer.Argument(help="New priority; higher runs first")],
) -> None:
    """Change a queued run's priority."""
    opts = _options(ctx)
    typer.echo(opts.open().queue.set_priority(run_id, value, ctx=opts.log()).describe())


# Schedules

ScheduleId = Annotated[int, typer.Argument(help="Schedule ID (see `schedules list`)")]
EveryOption = Annotated[tasks.Every | None, typer.Option(help="How often it runs")]
MinuteOption = Annotated[int | None, typer.Option(help="hourly: the minute of each hour, 0 to 59")]
AtOption = Annotated[str | None, typer.Option(help="daily and weekly: this computer's local time, HH:MM")]
DayOption = Annotated[list[tasks.Day] | None, typer.Option("--day", help="weekly: a day; repeat for more")]


@schedules_cli.command("list")
def list_schedules(
    ctx: typer.Context, as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False
) -> None:
    """List the schedules: when each runs next, how its last run went, and any problem."""
    app = _open_for_reading(ctx)
    states = tasks.schedules(app)
    if as_json:
        typer.echo(_json([state.as_dict() for state in states]))
        return
    if not states:
        typer.echo("No schedules")
    for state in states:
        _print_schedule(app, state)
    if not tasks.worker_count(app):
        typer.echo(f"No worker is running, so schedules queue nothing. Start one with: {tasks.worker_command(app)}")


@schedules_cli.command("add")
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
    opts = _options(ctx)
    app = opts.open()
    state = tasks.create_schedule(
        app, repo, task, values, timing=timing, ctx=opts.log(), dry_run=dry_run, enabled=not paused
    )
    _print_schedule(app, state)


@schedules_cli.command("edit")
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
    opts = _options(ctx)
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
    _print_schedule(app, state)


@schedules_cli.command("pause")
def pause_schedule(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Stop a schedule from queueing runs until you resume it. A run it already queued stays."""
    _switch_schedule(ctx, schedule_id, enabled=False)


@schedules_cli.command("resume")
def resume_schedule(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Let a paused schedule queue runs again, from the next time that comes."""
    _switch_schedule(ctx, schedule_id, enabled=True)


@schedules_cli.command("delete")
def delete_schedule(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Delete a schedule. Its runs stay."""
    opts = _options(ctx)
    schedule = tasks.delete_schedule(opts.open(), schedule_id, ctx=opts.log())
    typer.echo(f"Deleted schedule {schedule_id} ({schedule.repo} {schedule.task}, {schedule.timing.describe()})")


def _switch_schedule(ctx: typer.Context, schedule_id: int, *, enabled: bool) -> None:
    opts = _options(ctx)
    app = opts.open()
    _print_schedule(app, tasks.change_schedule(app, schedule_id, ctx=opts.log(), enabled=enabled))


def _given_times(minute: int | None, at: str | None, days: Sequence[tasks.Day] | None) -> dict[str, Any]:
    """The time options that were given, as check_timing() takes them."""
    given = {"minute": minute, "at": at, "days": days or None}
    return {name: value for name, value in given.items() if value is not None}


def _print_schedule(app: tasks.App, state: tasks.ScheduleState) -> None:
    schedule = state.schedule
    dry_run = " (dry run)" if schedule.dry_run else ""
    typer.echo(f"{schedule.schedule_id}  {schedule.repo} {schedule.task}{dry_run}  {schedule.timing.describe()}")
    if schedule.inputs:
        typer.echo(f"  inputs    {json.dumps(schedule.inputs)}")
    typer.echo(f"  next run  {_local(app, schedule.next_run_at) if schedule.next_run_at else 'paused'}")
    if schedule.last_run_at:
        result = schedule.last_run.describe() if schedule.last_run else f"{schedule.last_run_id} (deleted since)"
        typer.echo(f"  last run  {_local(app, schedule.last_run_at)}: {result}")
    if schedule.skipped:
        typer.echo(f"  skipped   {_local(app, schedule.skipped.at)}: {schedule.skipped.reason}")
    if state.problem:
        typer.echo(f"  problem   {state.problem}; it queues nothing until that's fixed")


def _local(app: tasks.App, moment: str) -> str:
    return f"{tasks.local_time(app, moment):%a %Y-%m-%d %H:%M}"


# Worker and runs' processes


@cli.command("worker")
def worker(ctx: typer.Context) -> None:
    """Queue the runs of due schedules and start queued runs, each in its own process, until Ctrl+C. Runs still going
    keep running and record their own result."""
    opts = _options(ctx)
    app = opts.open(console_level=None)
    stop = threading.Event()
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    typer.echo(f"Worker started ({app.config.environment}); press Ctrl+C to stop")
    try:
        tasks.run_worker(app, stop, ctx=opts.log())
    except KeyboardInterrupt:
        typer.echo("Worker stopped")


@cli.command(tasks.RUN_CLAIMED_COMMAND, hidden=True)
def run_claimed(run_id: Annotated[str, typer.Argument(help="Run ID")]) -> int:
    """A run's own process, started by the worker."""
    return tasks.run_claimed(run_id)


# Config, alerts and database


@config_cli.command("show")
def config_show(
    ctx: typer.Context, scope: Annotated[str | None, typer.Option(help="Include this scope's file")] = None
) -> None:
    """Every setting, its value (secrets masked) and the file or variable that set it."""
    opts = _options(ctx)
    config = tasks.read_config(config_dir=opts.config_dir, environment=opts.environment, scope=scope)
    typer.echo(f"environment: {config.environment}  config: {config.config_dir}")
    for line in config.describe():
        typer.echo(line)


@alerts_cli.command("test")
def alerts_test(ctx: typer.Context) -> int:
    """Send a test message to every enabled alert service, and say whether each one took it."""
    opts = _options(ctx)
    results = tasks.send_test_alerts(tasks.read_config(config_dir=opts.config_dir, environment=opts.environment))
    for result in results:
        typer.echo(f"{result.service}: {f'failed: {result.error}' if result.error else 'sent'}")
    return EXIT_FAILED if any(result.error for result in results) else EXIT_OK


@db_cli.command("backup")
def db_backup(
    ctx: typer.Context, target: Annotated[Path, typer.Argument(help="Backup file, or a folder to put one in")]
) -> None:
    """Copy the database while the app keeps running."""
    typer.echo(f"Backed up to {tasks.backup_database(_options(ctx).open(), target)}")


# Output


def _print_runs(records: Sequence[RunRecord], *, as_json: bool) -> None:
    if as_json:
        typer.echo(_json([dataclasses.asdict(record) for record in records]))
        return
    if not records:
        typer.echo("No runs")
    for record in records:
        typer.echo(record.describe())


def _json(value: object) -> str:
    return json.dumps(value, indent=2, default=str)
