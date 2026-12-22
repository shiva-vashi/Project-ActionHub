"""The command line: queue, run, schedule and cancel tasks, run the worker, show the config, test alerts, back up the
database.

Every command only parses its options and calls tasks. They're in the modules beside this one, by what they're for;
this one names them, in the order --help lists them. Errors the app knows (bad inputs, an unknown run) print one
line on stderr and exit 1; `run --now` and `run --wait` exit with the run's code (see EXIT_* in core.tasking).
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from project_action_hub import tasks
from project_action_hub.core.logging import accept_tracking_id, shutdown_logging
from project_action_hub.interfaces.command_line import exit_code
from project_action_hub.interfaces.console import admin_commands, queue_commands, read_commands, schedule_commands
from project_action_hub.interfaces.console.options import Options

PROG_NAME = "project-action-hub"

cli = typer.Typer(name=PROG_NAME, no_args_is_help=True, add_completion=False, help=__doc__.split("\n\n")[0])
config_cli = typer.Typer(no_args_is_help=True, help="Show the config.")
db_cli = typer.Typer(no_args_is_help=True, help="Database maintenance.")
alerts_cli = typer.Typer(no_args_is_help=True, help="Alerts about runs that ended.")
schedules_cli = typer.Typer(no_args_is_help=True, help="Have the worker queue runs of repositories' tasks by itself.")
cli.add_typer(schedules_cli, name="schedules")
cli.add_typer(alerts_cli, name="alerts")
cli.add_typer(config_cli, name="config")
cli.add_typer(db_cli, name="db")

cli.command("tasks")(read_commands.list_tasks)
cli.command("repos")(read_commands.list_repos)
cli.command("run")(queue_commands.run)
cli.command("run-repo")(queue_commands.run_repo)
cli.command("runs")(read_commands.runs)
cli.command("queue")(read_commands.queue)
cli.command("show")(read_commands.show)
cli.command("output")(read_commands.output)
cli.command("cancel")(queue_commands.cancel)
cli.command("priority")(queue_commands.priority)
schedules_cli.command("list")(schedule_commands.list_schedules)
schedules_cli.command("add")(schedule_commands.add_schedule)
schedules_cli.command("edit")(schedule_commands.edit_schedule)
schedules_cli.command("pause")(schedule_commands.pause_schedule)
schedules_cli.command("resume")(schedule_commands.resume_schedule)
schedules_cli.command("delete")(schedule_commands.delete_schedule)
cli.command("worker")(admin_commands.worker)
cli.command(tasks.RUN_CLAIMED_COMMAND, hidden=True)(admin_commands.run_claimed)
config_cli.command("show")(admin_commands.config_show)
alerts_cli.command("test")(admin_commands.alerts_test)
db_cli.command("backup")(admin_commands.db_backup)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code."""
    args = list(argv) if argv is not None else None
    try:
        return exit_code(lambda: cli(args=args, prog_name=PROG_NAME, standalone_mode=False))
    finally:
        shutdown_logging()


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
