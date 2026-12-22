"""Tests for LogContext: IDs, child contexts, spans and the active context."""

import logging
from datetime import UTC, datetime

import pytest

from project_action_hub.core.logging import Category, LogContext, LogEvent, Outcome, current
from project_action_hub.core.logging.context import accept_tracking_id, new_run_id, new_tracking_id


def events(caplog: pytest.LogCaptureFixture) -> list[LogEvent]:
    found = (getattr(record, "event", None) for record in caplog.records)
    return [event for event in found if isinstance(event, LogEvent)]


def test_start_valid_tracking_id_is_kept() -> None:
    # Act
    ctx = LogContext.start("req-123", scope="alpha", task="import")

    # Assert
    assert (ctx.tracking_id, ctx.scope, ctx.task) == ("req-123", "alpha", "import")


@pytest.mark.parametrize("given", [None, "", "  ", "has space", "x" * 129, "bad\nline"])
def test_start_missing_or_unsafe_tracking_id_gets_a_new_one(given: str | None) -> None:
    # Act
    ctx = LogContext.start(given)

    # Assert
    assert ctx.tracking_id.startswith("trk-")
    assert len(ctx.tracking_id) == 36


def test_accept_tracking_id_surrounding_spaces_are_trimmed() -> None:
    assert accept_tracking_id("  abc:1.2_3-4  ") == "abc:1.2_3-4"


def test_new_ids_are_unique_and_prefixed() -> None:
    # Act
    tracking = {new_tracking_id() for _ in range(50)}
    runs = {new_run_id(datetime(2026, 12, 12, 10, tzinfo=UTC)) for _ in range(50)}

    # Assert
    assert len(tracking) == 50
    assert len(runs) == 50
    assert all(run.startswith("run-") for run in runs)


def test_child_changes_copy_and_leaves_parent_unchanged() -> None:
    # Arrange
    parent = LogContext.start("trk-1")

    # Act
    child = parent.child(run_id="run-1", step="download")

    # Assert
    assert (child.tracking_id, child.run_id, child.step) == ("trk-1", "run-1", "download")
    assert (parent.run_id, parent.step) == ("", "")


def test_info_sends_event_with_context_ids_and_metadata(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    ctx = LogContext.start("trk-1").child(run_id="run-1", task="import")
    caplog.set_level(logging.DEBUG)

    # Act
    ctx.info("Imported", "orders.import", rows=3)

    # Assert
    [event] = events(caplog)
    assert (event.tracking_id, event.run_id, event.task) == ("trk-1", "run-1", "import")
    assert (event.category, event.operation, event.message) == (Category.LOG, "orders.import", "Imported")
    assert event.metadata == {"rows": 3}
    assert caplog.records[0].levelno == logging.INFO


def test_debug_and_warning_use_their_levels_and_default_operation(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    ctx = LogContext.start("trk-1").child(task="import")
    caplog.set_level(logging.DEBUG)

    # Act
    ctx.debug("detail")
    ctx.warning("careful")

    # Assert
    assert [r.levelno for r in caplog.records] == [logging.DEBUG, logging.WARNING]
    assert [e.operation for e in events(caplog)] == ["import", "import"]


def test_error_with_exception_records_type_code_and_stack(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    ctx = LogContext.start("trk-1")

    # Act
    try:
        raise TimeoutError("too slow")
    except TimeoutError as exc:
        ctx.error("Download failed", "orders.download", exc=exc, url="https://example.test")

    # Assert
    [event] = events(caplog)
    assert event.outcome == Outcome.FAILURE
    assert event.error is not None
    assert (event.error.type, event.error.code, event.error.retryable) == ("TimeoutError", "timeout", True)
    assert "TimeoutError: too slow" in event.error.stack_trace
    assert event.metadata == {"url": "https://example.test"}
    assert caplog.records[0].levelno == logging.ERROR


def test_error_without_exception_uses_given_code(caplog: pytest.LogCaptureFixture) -> None:
    # Act
    LogContext.start("trk-1").error("No rows", code="not_found")

    # Assert
    [event] = events(caplog)
    assert event.error is not None
    assert (event.error.code, event.error.message, event.operation) == ("not_found", "No rows", "log")


def test_span_success_logs_one_timed_info_event(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    ctx = LogContext.start("trk-1")
    caplog.set_level(logging.INFO)

    # Act
    with ctx.span("orders.download", url="u") as span:
        span.add(rows=2)

    # Assert
    [event] = events(caplog)
    assert (event.operation, event.category, event.outcome) == ("orders.download", Category.METHOD, Outcome.SUCCESS)
    assert event.metadata == {"url": "u", "rows": 2}
    assert event.duration_ms is not None
    assert event.duration_ms >= 0
    assert event.start_time
    assert event.end_time
    assert caplog.records[0].levelno == logging.INFO


def test_span_exception_logs_warning_with_error_and_reraises(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    ctx = LogContext.start("trk-1")

    def download() -> None:
        raise ConnectionError("refused")

    # Act
    with pytest.raises(ConnectionError), ctx.span("orders.download"):
        download()

    # Assert
    [event] = events(caplog)
    assert event.outcome == Outcome.FAILURE
    assert event.error is not None
    assert event.error.code == "connection"
    assert caplog.records[0].levelno == logging.WARNING


def test_span_fail_logs_error_without_raising(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    ctx = LogContext.start("trk-1")

    # Act
    with ctx.span("orders.validate") as span:
        span.fail("3 rows invalid", code="validation")

    # Assert
    [event] = events(caplog)
    assert (event.outcome, event.message) == (Outcome.FAILURE, "3 rows invalid")
    assert event.error is not None
    assert event.error.code == "validation"
    assert caplog.records[0].levelno == logging.ERROR


def test_span_fail_without_details_keeps_operation_message(caplog: pytest.LogCaptureFixture) -> None:
    # Act
    with LogContext.start("trk-1").span("orders.validate") as span:
        span.fail()

    # Assert
    [event] = events(caplog)
    assert (event.message, event.error) == ("", None)


@pytest.mark.parametrize("method", ["add", "fail"])
def test_span_methods_outside_a_span_raise_runtime_error(method: str) -> None:
    # Arrange
    ctx = LogContext.start("trk-1")

    # Act / Assert
    with pytest.raises(RuntimeError, match="needs a span"):
        getattr(ctx, method)()


def test_span_is_active_inside_block_and_restored_after() -> None:
    # Arrange
    ctx = LogContext.start("trk-1")

    # Act
    with ctx.span("outer") as outer:
        inside_outer = current()
        with outer.span("inner") as inner:
            inside_inner = current()
        after_inner = current()
    after = current()

    # Assert
    assert inside_outer is outer
    assert inside_inner is inner
    assert after_inner is outer
    assert after is None


def test_child_of_span_context_is_outside_the_span() -> None:
    # Arrange
    ctx = LogContext.start("trk-1")

    # Act
    with ctx.span("outer") as span:
        child = span.child(step="next")

    # Assert
    assert child.event is None
    assert span.event is not None


def test_span_messages_inside_use_span_operation(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    caplog.set_level(logging.INFO)

    # Act
    with LogContext.start("trk-1").span("orders.download") as span:
        span.info("halfway")

    # Assert
    assert [e.operation for e in events(caplog)] == ["orders.download", "orders.download"]


def test_activate_makes_context_current_for_block() -> None:
    # Arrange
    ctx = LogContext.start("trk-1")

    # Act
    with ctx.activate():
        inside = current()

    # Assert
    assert inside is ctx
    assert current() is None


def test_for_logger_sends_through_named_logger(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    caplog.set_level(logging.INFO)

    # Act
    LogContext.start("trk-1").for_logger("project_action_hub.ops.orders").info("hello")

    # Assert
    assert caplog.records[0].name == "project_action_hub.ops.orders"
