"""The commands that queue a run, see it through, or change one: run, run-repo, cancel, priority."""

import json
from typing import Annotated

import typer

from project_action_hub import tasks
from project_action_hub.core.tasking import EXIT_BUSY, EXIT_CANCELLED, EXIT_FAILED, EXIT_OK, RunRecord, RunStatus
from project_action_hub.interfaces.console.options import QUIET, SOURCE, options_of
from project_action_hub.interfaces.console.params import parse_params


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
    opts = options_of(ctx)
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
    opts = options_of(ctx)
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
        record = app.queue.get(run_id)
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


def cancel(ctx: typer.Context, run_id: Annotated[str, typer.Argument(help="Run ID")]) -> None:
    """Cancel a queued run, or ask a running one to stop at its next step."""
    opts = options_of(ctx)
    record = opts.open().queue.cancel(run_id, ctx=opts.log())
    if record.status is RunStatus.RUNNING:
        typer.echo(f"{run_id}: asked to cancel; it stops at its next step")
    else:
        typer.echo(record.describe())


def priority(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="Run ID")],
    value: Annotated[int, typer.Argument(help="New priority; higher runs first")],
) -> None:
    """Change a queued run's priority."""
    opts = options_of(ctx)
    typer.echo(opts.open().queue.set_priority(run_id, value, ctx=opts.log()).describe())
