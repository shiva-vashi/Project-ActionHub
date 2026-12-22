"""A LogEvent as an Elastic Common Schema document, for dashboards.

IDs on every document:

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
from typing import Any

from project_action_hub.core.logging.events import METADATA_SLOTS, LogEvent, truncate

ECS_VERSION = "8.11.0"
MAX_MESSAGE = 2048
MAX_STACK_TRACE = 16384
HOSTNAME = socket.gethostname()
APP_SCHEMA = 1  # app.schema: the version of the shared Metrics-Nest event schema these documents follow
# Python level names the shared schema doesn't have, and what's written for them.
LEVEL_NAMES = {"critical": "error", "fatal": "error", "warn": "warning"}


def ecs_document(event: LogEvent, *, service_name: str, service_version: str) -> dict[str, Any]:
    """`event` as one Elastic Common Schema document."""
    doc: dict[str, Any] = {
        "@timestamp": event.timestamp,
        "message": truncate(event.summary(), MAX_MESSAGE),
        "log": {"level": ecs_level(event.level), "logger": event.logger},
        "ecs": {"version": ECS_VERSION},
        "service": {"name": service_name, "version": service_version},
        "host": {"name": HOSTNAME},
        "event": {
            "kind": "event",
            "dataset": event.category,
            "action": event.operation,
            "outcome": event.outcome,
            "start": event.start_time,
            "end": event.end_time,
            # ECS durations are nanoseconds.
            "duration": int(event.duration_ms * 1_000_000) if event.duration_ms is not None else None,
        },
        "trace": {"id": event.tracking_id},
        "app": {
            "run_id": event.run_id,
            "batch_id": event.batch_id,
            "schema": APP_SCHEMA,
            # The shared template's three-level grouping, reused for scope, task and step.
            "channel": event.scope,
            "playlist": event.task,
            "topic": event.step,
            "retryable": event.error.retryable if event.error else None,
        },
    }
    for i, (name, value) in enumerate(event.metadata_slots(), 1):
        doc["app"][f"metadataKey{i}Name"] = name
        doc["app"][f"metadataKey{i}Value"] = value
    if len(event.metadata) > METADATA_SLOTS:
        doc["app"]["metadataDropped"] = len(event.metadata) - METADATA_SLOTS
    if event.error:
        doc["error"] = {
            "type": event.error.type,
            "code": event.error.code,
            "message": truncate(event.error.message, MAX_MESSAGE),
            "stack_trace": truncate(event.error.stack_trace, MAX_STACK_TRACE),
        }
    return compact(doc)


def ecs_level(level: str) -> str:
    """The level as the shared schema spells it: debug, info, warning or error (CRITICAL is written as error)."""
    name = level.lower()
    return LEVEL_NAMES.get(name, name)


def compact(data: dict[str, Any]) -> dict[str, Any]:
    """`data` without None, "" or empty objects, so documents only carry fields that were set."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        cleaned = compact(value) if isinstance(value, dict) else value
        if cleaned not in (None, "", {}):
            out[key] = cleaned
    return out
