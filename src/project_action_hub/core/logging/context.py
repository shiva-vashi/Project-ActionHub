"""LogContext: the IDs every method receives and passes down, so one tracking ID follows a request end to end.

Every method in tasks, ops and services takes a `ctx: LogContext` argument and passes it, or a child of it, to
what it calls. The context is immutable: child() returns a copy, so passing one down never changes the caller's.

    ctx = LogContext.start(tracking_id=request_header)      # at the entry point
    run_ctx = ctx.child(run_id=run.id, task="import")       # in the task runner
    with run_ctx.span("orders.download", url=url) as span:  # times the block, logs one event for it
        rows = download(url, ctx=span)
        span.add(rows=len(rows))

While a span runs it's also the active context, so plain `logging.getLogger(__name__).info(...)` lines, from this
project or a library, carry the same IDs.
"""

import logging
import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from project_action_hub.core.logging.events import Category, ErrorInfo, LogEvent, Outcome

LOGGER_NAME = "project_action_hub"
MAX_TRACKING_ID = 128
TRACKING_ID = re.compile(r"^[A-Za-z0-9._:-]+$")
RUN_ID = re.compile(r"run-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}")

_active: ContextVar[LogContext | None] = ContextVar("app_log_context", default=None)


@dataclass(frozen=True, slots=True)
class LogContext:
    tracking_id: str = ""
    run_id: str = ""
    batch_id: str = ""
    scope: str = ""
    task: str = ""
    step: str = ""
    logger_name: str = LOGGER_NAME
    # The event of the span this context runs inside, if any.
    event: LogEvent | None = field(default=None, compare=False, repr=False)

    @classmethod
    def start(cls, tracking_id: str | None = None, *, scope: str = "", task: str = "") -> LogContext:
        """The root context of a request: the caller's tracking ID when it's valid, else a new one."""
        return cls(tracking_id=accept_tracking_id(tracking_id) or new_tracking_id(), scope=scope, task=task)

    def child(self, **changes: str) -> LogContext:
        """A copy with some IDs replaced, outside any span."""
        return replace(self, event=None, **changes)

    def for_logger(self, name: str) -> LogContext:
        """A copy that logs through the logger `name` (usually the calling module's __name__)."""
        return replace(self, logger_name=name)

    # Events

    def new_event(self, category: str, operation: str, **fields: object) -> LogEvent:
        event = LogEvent(
            category=category,
            operation=operation,
            tracking_id=self.tracking_id,
            run_id=self.run_id,
            batch_id=self.batch_id,
            scope=self.scope,
            task=self.task,
            step=self.step,
        )
        for name, value in fields.items():
            setattr(event, name, value)
        return event

    def send(self, event: LogEvent, level: int = logging.INFO) -> LogEvent:
        logging.getLogger(self.logger_name).log(level, "%s", event.summary(), extra={"event": event})
        return event

    def debug(self, message: str, operation: str = "", **metadata: object) -> LogEvent:
        return self._message(logging.DEBUG, message, operation, Category.LOG, metadata)

    def info(self, message: str, operation: str = "", **metadata: object) -> LogEvent:
        return self._message(logging.INFO, message, operation, Category.LOG, metadata)

    def warning(self, message: str, operation: str = "", **metadata: object) -> LogEvent:
        return self._message(logging.WARNING, message, operation, Category.LOG, metadata)

    def error(
        self, message: str, operation: str = "", *, exc: BaseException | None = None, code: str = "", **metadata: object
    ) -> LogEvent:
        """Log a failure at ERROR. With `exc`: its type, code and stack trace; `code` overrides the code."""
        error = ErrorInfo.from_exception(exc) if exc else ErrorInfo(type="Error", message=message, code="unknown")
        if code:
            error.code = code
        event = self.new_event(Category.ERROR, operation or self._operation(), message=message, error=error)
        event.outcome = Outcome.FAILURE
        event.metadata.update(metadata)
        return self.send(event, logging.ERROR)

    def add(self, **metadata: object) -> None:
        """Add details to the event of the span this context runs in. Raises RuntimeError outside a span."""
        if self.event is None:
            raise RuntimeError("add() needs a span: call it inside `with ctx.span(...) as span`")
        self.event.metadata.update(metadata)

    def fail(self, message: str = "", code: str = "") -> None:
        """Mark the running span failed without raising: it's then logged at ERROR."""
        if self.event is None:
            raise RuntimeError("fail() needs a span: call it inside `with ctx.span(...) as span`")
        self.event.outcome = Outcome.FAILURE
        if message:
            self.event.message = message
        if code:
            self.event.error = ErrorInfo(type="Error", message=message, code=code)

    @contextmanager
    def span(self, operation: str, category: str = Category.METHOD, **metadata: object) -> Iterator[LogContext]:
        """Time the block and log one event for it; re-raises any exception.

        Logged at INFO, at ERROR when the block called fail(), and at WARNING when it raised: the caller may
        still retry or handle it, and logs the final failure itself."""
        event = self.new_event(category, operation, start_time=now_iso())
        event.metadata.update(metadata)
        inner = replace(self, event=event)
        token = _active.set(inner)
        started = time.perf_counter()

        def finish() -> None:
            _active.reset(token)
            event.end_time = now_iso()
            event.duration_ms = round((time.perf_counter() - started) * 1000, 3)

        try:
            yield inner
        except BaseException as exc:
            finish()
            event.outcome = Outcome.FAILURE
            event.error = ErrorInfo.from_exception(exc)
            self.send(event, logging.WARNING)
            raise
        finish()
        self.send(event, logging.ERROR if event.outcome == Outcome.FAILURE else logging.INFO)

    @contextmanager
    def activate(self) -> Iterator[LogContext]:
        """Make this the active context for the block, so plain log lines carry its IDs."""
        token = _active.set(self)
        try:
            yield self
        finally:
            _active.reset(token)

    def _message(
        self, level: int, message: str, operation: str, category: str, metadata: dict[str, object]
    ) -> LogEvent:
        event = self.new_event(category, operation or self._operation(), message=message)
        event.metadata.update(metadata)
        return self.send(event, level)

    def _operation(self) -> str:
        return self.event.operation if self.event else self.step or self.task or "log"


def current() -> LogContext | None:
    """The active context: the innermost running span, or one made active with activate()."""
    return _active.get()


def new_tracking_id() -> str:
    return f"trk-{uuid.uuid4().hex}"


def new_run_id(moment: datetime) -> str:
    """The ID of a run queued at `moment`."""
    return f"run-{moment.astimezone(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"


def is_run_id(text: str) -> bool:
    """Whether `text` is exactly in the form new_run_id() makes."""
    return RUN_ID.fullmatch(text) is not None


def accept_tracking_id(value: str | None) -> str | None:
    """A caller's tracking ID (an X-Request-ID header, a --tracking-id flag) when it's safe to log, else None."""
    if value is None:
        return None
    value = value.strip()
    return value if value and len(value) <= MAX_TRACKING_ID and TRACKING_ID.match(value) else None


def now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="milliseconds")
