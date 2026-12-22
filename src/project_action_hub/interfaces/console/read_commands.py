"""The commands that show what there is: tasks, repos, runs, queue, show, output."""

import dataclasses
import json
from typing import Annotated

import typer

from project_action_hub import tasks
from project_action_hub.core.tasking import EXIT_FAILED, EXIT_OK, RunStatus
from project_action_hub.interfaces.console.options import open_for_reading, options_of
from project_action_hub.interfaces.console.printing import (
    print_progress,
    print_runs,
    print_text,
    step_line,
    terminal_text,
    to_json,
)

TAIL_BYTES = 8 * 1024 * 1024  # `output --tail` reads at most this much of the file's end


def list_tasks() -> None:
    """List the tasks that can be queued."""
    for spec in tasks.REGISTRY.public():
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


def list_repos(ctx: typer.Context, as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False) -> int:
    """List the onboarded repositories and their tasks. Exits 1 when a repository's manifest can't be used."""
    repos = options_of(ctx).open().repos.repos()
    if as_json:
        typer.echo(to_json([dataclasses.asdict(repo) for repo in repos]))
    else:
        for repo in repos:
            typer.echo(f"{repo.name}  ({repo.path})")
            typer.echo(f"  {repo.description}" if repo.ok else "  manifest can't be used:")
            for problem in repo.problems:
                typer.echo(f"    {problem}")
            for task in repo.tasks:
                typer.echo(f"  {task.name:<24} {task.description}")
    return EXIT_OK if all(repo.ok for repo in repos) else EXIT_FAILED


def runs(
    ctx: typer.Context,
    status: Annotated[RunStatus | None, typer.Option(help="Only runs with this status")] = None,
    task: Annotated[str | None, typer.Option(help="Only runs of this task")] = None,
    limit: Annotated[int, typer.Option(min=1, help="At most this many, newest first")] = 20,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
) -> None:
    """List recent runs."""
    app = open_for_reading(ctx)
    statuses = [status] if status else []
    print_runs(app.queue.history(statuses=statuses, task=task, limit=limit), as_json=as_json)


def queue(ctx: typer.Context, as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False) -> None:
    """List running runs, then queued runs in the order they will start, and whether a worker is running."""
    app = open_for_reading(ctx)
    print_runs([*app.queue.running(), *app.queue.queued()], as_json=as_json)
    if not as_json:
        workers = tasks.worker_count(app)
        typer.echo(
            f"Workers running: {workers}"
            if workers
            else f"No worker is running, so queued runs don't start. Start one with: {tasks.worker_command(app)}"
        )


def show(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="Run ID")],
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
) -> None:
    """Show one run and its steps, and for a repository task, how far it got."""
    app = open_for_reading(ctx)
    record = app.queue.get(run_id)
    steps = app.queue.steps(run_id)
    progress = tasks.repo_progress(app, run_id)
    if as_json:
        typer.echo(
            to_json(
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
        typer.echo(f"  step {step_line(step)}")
    if progress is not None:
        print_progress(progress)


def output(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="Run ID")],
    stderr: Annotated[bool, typer.Option("--stderr", help="Its standard error instead of its standard output")] = False,
    tail: Annotated[int | None, typer.Option(min=1, help="Only the last N lines (default: everything)")] = None,
) -> None:
    """Print what a repository task run's command printed so far."""
    app = options_of(ctx).open()
    record = app.queue.get(run_id)
    stream = tasks.OutputStream.STDERR if stderr else tasks.OutputStream.STDOUT
    if tail is None:
        print_text(tasks.repo_output_text(app, record, stream))
    else:
        end = tasks.repo_output_tail(app, record, stream, max_lines=tail, max_bytes=TAIL_BYTES)
        if end.size:
            typer.echo(terminal_text(end.text))
