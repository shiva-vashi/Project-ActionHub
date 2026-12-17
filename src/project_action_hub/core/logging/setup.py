"""Where log events go: the console, a readable log, and an ECS JSON log for dashboards.

A long-running process (the worker, the API, a console command) writes the daily files:

    <logs_dir>/app.log                  one readable line per event; rotates at midnight
    <logs_dir>/events.jsonl             one ECS JSON document per event (for Filebeat → Elasticsearch)

A run's own process writes its run's files instead, which never rotate, so no two processes ever rotate the same
file (Windows can't rename a file another process has open):

    <logs_dir>/<run_id>.log
    <logs_dir>/<run_id>-events.jsonl

Every ECS JSON file ends in `events.jsonl`, the name Metrics-Nest's Filebeat reads
(`<APP_LOGS_ROOT>/*/Logs/*events.jsonl*`).

Daily files keep `logging.retention_days` days; the worker deletes run files older than that.
"""

import logging
import sys
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import TextIO

from project_action_hub import __version__
from project_action_hub.core.config.models import LoggingSettings
from project_action_hub.core.logging.formatters import EcsJsonFormatter, TextFormatter

TEXT_LOG = "app.log"
EVENTS_LOG = "events.jsonl"
# The worker deletes old run files by these patterns (run IDs start with "run-").
RUN_LOG_PATTERNS = ("run-*.log", "run-*-events.jsonl")
_HANDLER_MARK = "_project_action_hub_handler"


def configure_logging(
    settings: LoggingSettings,
    logs_dir: Path,
    *,
    console_level: str | None = None,
    stream: TextIO | None = None,
) -> None:
    """Send every log record to the console and the two daily log files. Calling it again replaces the handlers it
    installed before. `console_level` changes only the console's level (e.g. WARNING for scheduled runs)."""
    files = (
        _daily_file(logs_dir / TEXT_LOG, settings.retention_days),
        _daily_file(logs_dir / EVENTS_LOG, settings.retention_days),
    )
    _install(settings, logs_dir, files, console_level=console_level, stream=stream)


def configure_run_logging(
    settings: LoggingSettings,
    logs_dir: Path,
    run_id: str,
    *,
    console_level: str | None = None,
    stream: TextIO | None = None,
) -> tuple[Path, Path]:
    """Like configure_logging(), for a run's own process: the files are the run's. Returns their paths."""
    text_path, events_path = run_log_paths(logs_dir, run_id)
    files = (
        logging.FileHandler(text_path, encoding="utf-8", delay=True),
        logging.FileHandler(events_path, encoding="utf-8", delay=True),
    )
    _install(settings, text_path.parent, files, console_level=console_level, stream=stream)
    return text_path, events_path


def run_log_paths(logs_dir: Path, run_id: str) -> tuple[Path, Path]:
    """The run's text log and ECS JSON log, directly in logs_dir."""
    return logs_dir / f"{run_id}.log", logs_dir / f"{run_id}-events.jsonl"


def _install(
    settings: LoggingSettings,
    folder: Path,
    files: tuple[logging.FileHandler, logging.FileHandler],
    *,
    console_level: str | None,
    stream: TextIO | None,
) -> None:
    shutdown_logging()
    folder.mkdir(parents=True, exist_ok=True)
    ecs = EcsJsonFormatter(service_name=settings.service_name, service_version=__version__)

    console = logging.StreamHandler(stream or sys.stderr)
    console.setLevel(console_level or settings.level)
    console.setFormatter(ecs if settings.console_format == "json" else TextFormatter())

    text_file, events_file = files
    text_file.setLevel(settings.level)
    text_file.setFormatter(TextFormatter())
    events_file.setLevel(settings.level)
    events_file.setFormatter(ecs)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in (console, text_file, events_file):
        setattr(handler, _HANDLER_MARK, True)
        root.addHandler(handler)
    for name in settings.quiet_loggers:
        logging.getLogger(name).setLevel(logging.WARNING)


def shutdown_logging() -> None:
    """Remove and close the handlers configure_logging() installed; other handlers stay."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)
            handler.close()


def _daily_file(path: Path, keep_days: int) -> TimedRotatingFileHandler:
    return TimedRotatingFileHandler(path, when="midnight", backupCount=keep_days, encoding="utf-8", delay=True)
