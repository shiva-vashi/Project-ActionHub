"""The options before the command (--env, --config-dir, --tracking-id), and opening the app with them."""

from dataclasses import dataclass
from pathlib import Path

import typer

from project_action_hub import tasks
from project_action_hub.core.logging import LogContext

SOURCE = "console"  # what queued a run submitted here
QUIET = "WARNING"  # console level for commands whose output is their result


@dataclass(frozen=True)
class Options:
    environment: str | None
    config_dir: Path | None
    tracking_id: str | None

    def open(self, *, console_level: str | None = QUIET) -> tasks.App:
        return tasks.open_app(config_dir=self.config_dir, environment=self.environment, console_level=console_level)

    def log(self) -> LogContext:
        return LogContext.start(self.tracking_id)


def options_of(ctx: typer.Context) -> Options:
    assert isinstance(ctx.obj, Options)  # noqa: S101 - set by the callback before any command
    return ctx.obj


def open_for_reading(ctx: typer.Context) -> tasks.App:
    """The app for a command that shows runs: any that died with its worker is recorded as abandoned first."""
    opts = options_of(ctx)
    app = opts.open()
    tasks.record_dead_runs(app, opts.log())
    return app
