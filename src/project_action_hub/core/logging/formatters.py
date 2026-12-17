"""Formatters: a readable line for people, an ECS JSON document for dashboards. Both start from the record's
LogEvent, or one built from a plain log line with the active context's IDs."""

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime

from project_action_hub.core.logging.context import current
from project_action_hub.core.logging.events import Category, ErrorInfo, LogEvent, Outcome

TEXT_FORMAT_DATE = "%Y-%m-%d %H:%M:%S"


def event_from_record(record: logging.LogRecord) -> LogEvent:
    """The record's LogEvent (a copy), or one made from a plain log line, stamped with time, level and logger."""
    event = getattr(record, "event", None)
    if isinstance(event, LogEvent):
        event = replace(event, metadata=dict(event.metadata))
    else:
        exc = record.exc_info[1] if record.exc_info else None
        error = ErrorInfo.from_exception(exc) if exc else None
        ctx = current()
        fields: dict[str, object] = {
            "message": record.getMessage(),
            "error": error,
            "outcome": Outcome.FAILURE if error or record.levelno >= logging.ERROR else Outcome.SUCCESS,
        }
        operation = f"{record.module}.{record.funcName}"
        category = Category.ERROR if error else Category.LOG
        event = ctx.new_event(category, operation, **fields) if ctx else LogEvent(category, operation)
        if ctx is None:
            for name, value in fields.items():
                setattr(event, name, value)
    stamp = datetime.fromtimestamp(record.created, tz=UTC).astimezone().isoformat(timespec="milliseconds")
    event.timestamp = stamp
    event.start_time = event.start_time or stamp
    event.end_time = event.end_time or stamp
    event.level = record.levelname
    event.logger = record.name
    return event


class TextFormatter(logging.Formatter):
    """`2026-12-12 10:00:00 INFO    [trk-…|run-…] module: message`"""

    def format(self, record: logging.LogRecord) -> str:
        event = event_from_record(record)
        ids = "|".join(part for part in (event.tracking_id, event.run_id, event.step) if part) or "-"
        when = datetime.fromtimestamp(record.created, tz=UTC).astimezone().strftime(TEXT_FORMAT_DATE)
        line = f"{when} {record.levelname:<7} [{ids}] {record.name}: {event.summary()}"
        if event.error and event.error.stack_trace and record.levelno >= logging.ERROR:
            line += "\n" + event.error.stack_trace
        return line


class EcsJsonFormatter(logging.Formatter):
    """One Elastic Common Schema JSON document per line."""

    def __init__(self, *, service_name: str, service_version: str, environment: str) -> None:
        super().__init__()
        self.service_name = service_name
        self.service_version = service_version
        self.environment = environment

    def format(self, record: logging.LogRecord) -> str:
        doc = event_from_record(record).to_ecs(
            service_name=self.service_name, service_version=self.service_version, environment=self.environment
        )
        return json.dumps(doc, ensure_ascii=False, default=str)
