"""The commands that run or look after an installation: worker, run-claimed, config show, alerts test, db backup."""

import signal
import threading
from pathlib import Path
from typing import Annotated

import typer

from project_action_hub import tasks
from project_action_hub.core.tasking import EXIT_FAILED, EXIT_OK
from project_action_hub.interfaces.console.options import options_of


def worker(ctx: typer.Context) -> None:
    """Queue the runs of due schedules and start queued runs, each in its own process, until Ctrl+C. Runs still going
    keep running and record their own result."""
    opts = options_of(ctx)
    app = opts.open(console_level=None)
    stop = threading.Event()
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    typer.echo(f"Worker started ({app.config.environment}); press Ctrl+C to stop")
    try:
        tasks.run_worker(app, stop, ctx=opts.log())
    except KeyboardInterrupt:
        typer.echo("Worker stopped")


def run_claimed(run_id: Annotated[str, typer.Argument(help="Run ID")]) -> int:
    """A run's own process, started by the worker."""
    return tasks.run_claimed(run_id)


def config_show(
    ctx: typer.Context, scope: Annotated[str | None, typer.Option(help="Include this scope's file")] = None
) -> None:
    """Every setting, its value (secrets masked) and the file or variable that set it."""
    opts = options_of(ctx)
    config = tasks.read_config(config_dir=opts.config_dir, environment=opts.environment, scope=scope)
    typer.echo(f"environment: {config.environment}  config: {config.config_dir}")
    for line in config.describe():
        typer.echo(line)


def alerts_test(ctx: typer.Context) -> int:
    """Send a test message to every enabled alert service, and say whether each one took it."""
    opts = options_of(ctx)
    results = tasks.send_test_alerts(tasks.read_config(config_dir=opts.config_dir, environment=opts.environment))
    for result in results:
        typer.echo(f"{result.service}: {f'failed: {result.error}' if result.error else 'sent'}")
    return EXIT_FAILED if any(result.error for result in results) else EXIT_OK


def db_backup(
    ctx: typer.Context, target: Annotated[Path, typer.Argument(help="Backup file, or a folder to put one in")]
) -> None:
    """Copy the database while the app keeps running."""
    typer.echo(f"Backed up to {tasks.backup_database(options_of(ctx).open(), target)}")
