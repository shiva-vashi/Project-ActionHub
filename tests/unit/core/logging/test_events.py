"""Tests for LogEvent: the readable summary and the ECS document."""

from project_action_hub.core.logging import Category, ErrorInfo, LogEvent, Outcome
from project_action_hub.core.logging.ecs import compact, ecs_document
from project_action_hub.core.logging.events import METADATA_SLOTS, slot_value, truncate


def ecs(event: LogEvent) -> dict[str, object]:
    return ecs_document(event, service_name="svc", service_version="1.2.3")


def test_summary_includes_message_duration_metadata_and_error() -> None:
    # Arrange
    event = LogEvent(Category.METHOD, "orders.download", message="Downloaded", duration_ms=12.4, metadata={"rows": 3})
    event.error = ErrorInfo(type="TimeoutError", message="slow", code="timeout")

    # Act
    text = event.summary()

    # Assert
    assert text == "Downloaded (12 ms) rows=3 [timeout] TimeoutError: slow"


def test_summary_without_message_uses_operation_and_outcome() -> None:
    assert LogEvent(Category.STEP, "step.download", outcome=Outcome.FAILURE).summary() == "step.download failure"


def test_ecs_document_maps_ids_timing_and_error_to_ecs_fields() -> None:
    # Arrange
    event = LogEvent(
        Category.STEP,
        "pipeline.download",
        message="done",
        tracking_id="trk-1",
        run_id="run-1",
        scope="alpha",
        task="import",
        step="download",
        duration_ms=1.5,
        level="INFO",
        logger="project_action_hub.ops",
        timestamp="2026-12-12T10:00:00.000+00:00",
        error=ErrorInfo(type="TimeoutError", message="slow", code="timeout", retryable=True),
    )

    # Act
    doc = ecs(event)

    # Assert
    assert doc["trace"] == {"id": "trk-1"}
    assert doc["service"] == {"name": "svc", "version": "1.2.3"}
    assert doc["log"] == {"level": "info", "logger": "project_action_hub.ops"}
    assert doc["event"] == {
        "kind": "event",
        "dataset": "step",
        "action": "pipeline.download",
        "outcome": "success",
        "duration": 1_500_000,
    }
    assert doc["app"] == {
        "run_id": "run-1",
        "schema": 1,
        "channel": "alpha",
        "playlist": "import",
        "topic": "download",
        "retryable": True,
    }
    assert doc["error"] == {"type": "TimeoutError", "code": "timeout", "message": "slow"}


def test_ecs_document_writes_levels_the_shared_schema_knows() -> None:
    # Arrange
    levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

    # Act
    written = [ecs(LogEvent(Category.LOG, "x", level=level))["log"] for level in levels]

    # Assert
    assert written == [{"level": name} for name in ("debug", "info", "warning", "error", "error")]


def test_ecs_document_metadata_goes_into_numbered_slots_and_counts_dropped() -> None:
    # Arrange
    metadata = {f"key{i}": i for i in range(METADATA_SLOTS + 2)}
    event = LogEvent(Category.LOG, "x", metadata=metadata)

    # Act
    app = ecs(event)["app"]

    # Assert
    assert isinstance(app, dict)
    assert (app["metadataKey1Name"], app["metadataKey1Value"]) == ("key0", "0")
    assert f"metadataKey{METADATA_SLOTS}Name" in app
    assert f"metadataKey{METADATA_SLOTS + 1}Name" not in app
    assert app["metadataDropped"] == 2


def test_slot_value_formats_each_type() -> None:
    assert [slot_value(v) for v in (True, False, None, 0.1234567, 7, "x")] == [
        "true",
        "false",
        "",
        "0.123457",
        "7",
        "x",
    ]


def test_truncate_long_text_ends_with_marker_within_limit() -> None:
    # Act
    text = truncate("a" * 100, 20)

    # Assert
    assert len(text) == 20
    assert text.endswith("… [truncated]")
    assert truncate("short", 20) == "short"


def test_compact_drops_empty_values_recursively() -> None:
    assert compact({"a": None, "b": "", "c": {"d": None}, "e": 0, "f": {"g": 1}}) == {"e": 0, "f": {"g": 1}}


def test_error_info_from_exception_without_stack_has_empty_trace() -> None:
    # Act
    info = ErrorInfo.from_exception(ValueError("bad"), with_stack=False)

    # Assert
    assert (info.type, info.message, info.code, info.stack_trace) == ("ValueError", "bad", "unknown", "")
