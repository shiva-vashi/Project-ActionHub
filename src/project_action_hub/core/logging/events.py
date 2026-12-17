"""LogEvent: one structured log record, written as text for people and as ECS JSON for dashboards.

IDs on every event:

    trace.id       tracking_id: one request, end to end (an API call, a console command, a scheduled run)
    app.run_id     one task run
    app.batch_id   one batch of items inside a run (optional)

Standard Elastic Common Schema fields are used where ECS has one (event.action, event.outcome, event.duration,
trace.id, error.*); app.* holds the rest. Extra details go in up to 10 name/value metadata slots
(app.metadataKey1Name / app.metadataKey1Value ...), so a shared index needs no new mapping per app.

The documents follow Metrics-Nest's shared event schema (its elasticsearch/index-template.json). Where in the app an
event came from uses the template's three-level grouping:

    app.channel    scope
    app.playlist   task
    app.topic      step
"""

import socket
import traceback
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from project_action_hub.core.logging.errors import classify_error

ECS_VERSION = "8.11.0"
METADATA_SLOTS = 10
MAX_SLOT_NAME = 64
MAX_SLOT_VALUE = 256
MAX_MESSAGE = 2048
MAX_STACK_TRACE = 16384
HOSTNAME = socket.gethostname()
APP_SCHEMA = 1  # app.schema: the version of the shared Metrics-Nest event schema these documents follow
# Python level names the shared schema doesn't have, and what's written for them.
LEVEL_NAMES = {"critical": "error", "fatal": "error", "warn": "warning"}


class Category(StrEnum):
    """What kind of work an event describes (ECS event.dataset). A fixed list, so dashboards can filter on it."""

    RUN = "run"
    BATCH = "batch"
    ITEM = "item"
    STEP = "step"
    METHOD = "method"
    HTTP = "http"
    STATE = "state"
    LOG = "log"
    ERROR = "error"


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    UNKNOWN = "unknown"


@dataclass
class ErrorInfo:
    type: str
    message: str
    code: str
    retryable: bool = False
    stack_trace: str = ""

    @classmethod
    def from_exception(cls, exc: BaseException, *, with_stack: bool = True) -> ErrorInfo:
        code, retryable = classify_error(exc)
        stack = "".join(traceback.format_exception(exc)).rstrip() if with_stack else ""
        return cls(type=type(exc).__name__, message=str(exc), code=code, retryable=retryable, stack_trace=stack)


@dataclass
class LogEvent:
    category: str
    operation: str  # dotted name of what ran: "orders.import", "pipeline.step.download"
    message: str = ""
    outcome: str = Outcome.SUCCESS
    tracking_id: str = ""
    run_id: str = ""
    batch_id: str = ""
    scope: str = ""
    task: str = ""
    step: str = ""
    start_time: str = ""
    end_time: str = ""
    duration_ms: float | None = None
    error: ErrorInfo | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # Stamped when the event is written
    timestamp: str = ""
    level: str = ""
    logger: str = ""

    def metadata_slots(self) -> list[tuple[str, str]]:
        return [(str(k)[:MAX_SLOT_NAME], slot_value(v)) for k, v in list(self.metadata.items())[:METADATA_SLOTS]]

    def summary(self) -> str:
        """One readable line for the console and the text log."""
        parts = [self.message or f"{self.operation} {self.outcome}"]
        if self.duration_ms is not None:
            parts.append(f"({self.duration_ms:.0f} ms)")
        if self.metadata:
            parts.append(" ".join(f"{k}={v}" for k, v in self.metadata_slots()))
        if self.error:
            parts.append(f"[{self.error.code}] {self.error.type}: {self.error.message}")
        return " ".join(parts)

    def to_ecs(self, *, service_name: str, service_version: str) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "@timestamp": self.timestamp,
            "message": truncate(self.summary(), MAX_MESSAGE),
            "log": {"level": ecs_level(self.level), "logger": self.logger},
            "ecs": {"version": ECS_VERSION},
            "service": {"name": service_name, "version": service_version},
            "host": {"name": HOSTNAME},
            "event": {
                "kind": "event",
                "dataset": self.category,
                "action": self.operation,
                "outcome": self.outcome,
                "start": self.start_time,
                "end": self.end_time,
                # ECS durations are nanoseconds.
                "duration": int(self.duration_ms * 1_000_000) if self.duration_ms is not None else None,
            },
            "trace": {"id": self.tracking_id},
            "app": {
                "run_id": self.run_id,
                "batch_id": self.batch_id,
                "schema": APP_SCHEMA,
                # The shared template's three-level grouping, reused for scope, task and step.
                "channel": self.scope,
                "playlist": self.task,
                "topic": self.step,
                "retryable": self.error.retryable if self.error else None,
            },
        }
        for i, (name, value) in enumerate(self.metadata_slots(), 1):
            doc["app"][f"metadataKey{i}Name"] = name
            doc["app"][f"metadataKey{i}Value"] = value
        if len(self.metadata) > METADATA_SLOTS:
            doc["app"]["metadataDropped"] = len(self.metadata) - METADATA_SLOTS
        if self.error:
            doc["error"] = {
                "type": self.error.type,
                "code": self.error.code,
                "message": truncate(self.error.message, MAX_MESSAGE),
                "stack_trace": truncate(self.error.stack_trace, MAX_STACK_TRACE),
            }
        return compact(doc)


def ecs_level(level: str) -> str:
    """The level as the shared schema spells it: debug, info, warning or error (CRITICAL is written as error)."""
    name = level.lower()
    return LEVEL_NAMES.get(name, name)


def slot_value(value: object) -> str:
    """A metadata value as text. Numbers stay plain digits so an index can sum and average them."""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif value is None:
        text = ""
    elif isinstance(value, float):
        text = repr(round(value, 6))
    else:
        text = str(value)
    return truncate(text, MAX_SLOT_VALUE)


def truncate(text: str, limit: int) -> str:
    marker = "… [truncated]"
    return text if len(text) <= limit else text[: limit - len(marker)] + marker


def compact(data: dict[str, Any]) -> dict[str, Any]:
    """`data` without None, "" or empty objects, so documents only carry fields that were set."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        cleaned = compact(value) if isinstance(value, dict) else value
        if cleaned not in (None, "", {}):
            out[key] = cleaned
    return out
