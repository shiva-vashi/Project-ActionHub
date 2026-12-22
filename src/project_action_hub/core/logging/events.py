"""LogEvent: one structured log record. The formatters write it as text for people (summary) and as ECS JSON for
dashboards (core.logging.ecs).

IDs on every event:

    tracking_id    one request, end to end (an API call, a console command, a scheduled run)
    run_id         one task run
    batch_id       one batch of items inside a run (optional)

Extra details go in `metadata`, written as up to 10 name/value slots.
"""

import traceback
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from project_action_hub.core.logging.errors import classify_error

METADATA_SLOTS = 10
MAX_SLOT_NAME = 64
MAX_SLOT_VALUE = 256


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
