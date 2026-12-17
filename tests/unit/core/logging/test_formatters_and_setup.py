"""Tests for the formatters and the log handlers configure_logging() installs."""

import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from project_action_hub.core.config import LoggingSettings
from project_action_hub.core.logging import (
    LogContext,
    configure_logging,
    configure_run_logging,
    run_log_paths,
    shutdown_logging,
)
from project_action_hub.core.logging.formatters import EcsJsonFormatter, TextFormatter, event_from_record
from project_action_hub.core.logging.setup import EVENTS_LOG, TEXT_LOG

LOGGER = logging.getLogger("tests.logging")


def logging_settings(**changes: object) -> LoggingSettings:
    values: dict[str, object] = {
        "level": "INFO",
        "console_format": "text",
        "retention_days": 3,
        "service_name": "svc",
        "quiet_loggers": ("noisy.lib",),
        **changes,
    }
    return LoggingSettings.model_validate(values)


def record(message: str = "hello", level: int = logging.INFO, exc: BaseException | None = None) -> logging.LogRecord:
    exc_info = (type(exc), exc, exc.__traceback__) if exc else None
    return LOGGER.makeRecord(LOGGER.name, level, __file__, 1, message, (), exc_info, func="run")


@pytest.fixture(autouse=True)
def clean_logging() -> Iterator[None]:
    yield
    shutdown_logging()


def test_event_from_record_plain_line_outside_context_has_no_ids() -> None:
    # Act
    event = event_from_record(record("plain"))

    # Assert
    assert (event.message, event.tracking_id, event.level, event.logger) == ("plain", "", "INFO", "tests.logging")
    assert event.operation.endswith(".run")
    assert event.timestamp


def test_event_from_record_plain_line_inside_context_takes_its_ids() -> None:
    # Arrange
    ctx = LogContext.start("trk-9").child(run_id="run-9")

    # Act
    with ctx.activate():
        event = event_from_record(record("plain"))

    # Assert
    assert (event.tracking_id, event.run_id) == ("trk-9", "run-9")


def test_event_from_record_exception_line_carries_error() -> None:
    # Arrange
    try:
        raise TimeoutError("slow")
    except TimeoutError as exc:
        rec = record("failed", logging.ERROR, exc)

    # Act
    event = event_from_record(rec)

    # Assert
    assert event.error is not None
    assert (event.error.code, event.outcome, event.category) == ("timeout", "failure", "error")


def test_text_formatter_line_has_level_ids_logger_and_stack_for_errors() -> None:
    # Arrange
    try:
        raise ValueError("bad")
    except ValueError as exc:
        rec = record("failed", logging.ERROR, exc)

    # Act
    with LogContext.start("trk-1").child(run_id="run-1").activate():
        line = TextFormatter().format(rec)

    # Assert
    first, *rest = line.splitlines()
    assert "ERROR   [trk-1|run-1] tests.logging: failed [unknown] ValueError: bad" in first
    assert "ValueError: bad" in rest[-1]


def test_text_formatter_without_ids_shows_dash() -> None:
    assert " [-] tests.logging: hello" in TextFormatter().format(record())


def test_ecs_formatter_writes_one_json_document() -> None:
    # Arrange
    formatter = EcsJsonFormatter(service_name="svc", service_version="9", environment="prod")

    # Act
    doc = json.loads(formatter.format(record("hello")))

    # Assert
    assert doc["message"] == "hello"
    assert doc["service"]["environment"] == "prod"
    assert doc["log"]["level"] == "info"


def test_configure_logging_writes_console_text_log_and_events_log(tmp_path: Path) -> None:
    # Arrange
    console = io.StringIO()
    configure_logging(logging_settings(), tmp_path / "logs", environment="dev", stream=console)

    # Act
    LogContext.start("trk-1").info("hello", "test.op", rows=2)
    logging.getLogger("tests").debug("hidden below INFO")
    shutdown_logging()

    # Assert
    assert "[trk-1] project_action_hub: hello rows=2" in console.getvalue()
    assert "hidden" not in console.getvalue()
    assert "hello rows=2" in (tmp_path / "logs" / TEXT_LOG).read_text(encoding="utf-8")
    [doc] = [json.loads(line) for line in (tmp_path / "logs" / EVENTS_LOG).read_text(encoding="utf-8").splitlines()]
    assert (doc["trace"]["id"], doc["event"]["action"], doc["service"]["name"]) == ("trk-1", "test.op", "svc")


def test_configure_logging_json_console_and_console_level(tmp_path: Path) -> None:
    # Arrange
    console = io.StringIO()
    configure_logging(
        logging_settings(console_format="json"), tmp_path, environment="prod", console_level="WARNING", stream=console
    )

    # Act
    LogContext.start("trk-1").info("quiet")
    LogContext.start("trk-1").warning("loud")

    # Assert
    lines = console.getvalue().splitlines()
    assert [json.loads(line)["message"] for line in lines] == ["loud"]


def test_configure_logging_twice_replaces_its_handlers_and_keeps_others(tmp_path: Path) -> None:
    # Arrange
    other = logging.NullHandler()
    logging.getLogger().addHandler(other)

    # Act
    configure_logging(logging_settings(), tmp_path, environment="dev", stream=io.StringIO())
    configure_logging(logging_settings(), tmp_path, environment="dev", stream=io.StringIO())

    # Assert
    handlers = logging.getLogger().handlers
    assert other in handlers
    assert sum(getattr(h, "_project_action_hub_handler", False) for h in handlers) == 3
    logging.getLogger().removeHandler(other)


def test_configure_logging_quiet_loggers_are_raised_to_warning(tmp_path: Path) -> None:
    # Act
    configure_logging(logging_settings(), tmp_path, environment="dev", stream=io.StringIO())

    # Assert
    assert logging.getLogger("noisy.lib").level == logging.WARNING


def test_configure_run_logging_writes_the_runs_own_files_and_no_daily_files(tmp_path: Path) -> None:
    # Arrange
    logs = tmp_path / "logs"
    console = io.StringIO()

    # Act
    paths = configure_run_logging(logging_settings(), logs, "run-1", environment="dev", stream=console)
    LogContext.start("trk-run").info("in the run", "test.run")
    shutdown_logging()

    # Assert
    assert paths == run_log_paths(logs, "run-1") == (logs / "runs" / "run-1.log", logs / "runs" / "run-1.jsonl")
    assert "in the run" in paths[0].read_text(encoding="utf-8")
    [doc] = [json.loads(line) for line in paths[1].read_text(encoding="utf-8").splitlines()]
    assert doc["trace"]["id"] == "trk-run"
    assert "in the run" in console.getvalue()
    assert not (logs / TEXT_LOG).exists()
    assert not (logs / EVENTS_LOG).exists()
