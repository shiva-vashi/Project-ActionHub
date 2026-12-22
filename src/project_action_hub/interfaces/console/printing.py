"""Printing runs, progress, schedules and a program's output."""

import dataclasses
import io
import json
import shlex
import subprocess
import sys
from collections.abc import Iterable, Sequence

import typer

from project_action_hub import tasks
from project_action_hub.core.tasking import RunRecord, StepRecord

SHOW_LOG_LINES = 20  # a repository task run's latest log lines that `show` prints


def print_runs(records: Sequence[RunRecord], *, as_json: bool) -> None:
    if as_json:
        typer.echo(to_json([dataclasses.asdict(record) for record in records]))
        return
    if not records:
        typer.echo("No runs")
    for record in records:
        typer.echo(record.describe())


def to_json(value: object) -> str:
    return json.dumps(value, indent=2, default=str)


def step_line(step: StepRecord) -> str:
    duration = "" if step.duration_ms is None else f" {step.duration_ms:g} ms"
    error = f" [{step.error_code}] {step.error_message or ''}" if step.error_code else ""
    return f"{step.seq} {step.name} {step.status}{duration} (attempt {step.attempt}){error}"


def print_progress(progress: tasks.RepoRunProgress) -> None:
    outcome = f" outcome={progress.outcome} exit={progress.exit_code}" if progress.outcome else ""
    typer.echo(f"  repo      {progress.repo} {progress.task} (attempt {progress.attempt}){outcome}")
    typer.echo(f"  command   {command_line(progress.argv)}")
    typer.echo(f"  progress  {progress.describe()}")
    for item in progress.items:
        error = f": {item.error_message}" if item.error_message else ""
        typer.echo(f"  item {item.status:<9} {item.name} ({item.item_id}){error}")
    for log in progress.logs[-SHOW_LOG_LINES:]:
        typer.echo(f"  log  {log.time} {log.level.upper():<7} {log.message}")


def print_text(chunks: Iterable[str]) -> None:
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


def print_schedule(app: tasks.App, state: tasks.ScheduleState) -> None:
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
