"""Logging: the LogContext every method receives, structured events, error codes, and the log handlers."""

from project_action_hub.core.logging.context import (
    LogContext,
    accept_tracking_id,
    current,
    is_run_id,
    new_run_id,
    new_tracking_id,
)
from project_action_hub.core.logging.errors import CLASSIFIER, ErrorClassifier, ErrorCode, classify_error
from project_action_hub.core.logging.events import Category, ErrorInfo, LogEvent, Outcome
from project_action_hub.core.logging.setup import (
    RUN_LOG_PATTERNS,
    configure_logging,
    configure_run_logging,
    run_log_paths,
    shutdown_logging,
)

__all__ = [
    "CLASSIFIER",
    "RUN_LOG_PATTERNS",
    "Category",
    "ErrorClassifier",
    "ErrorCode",
    "ErrorInfo",
    "LogContext",
    "LogEvent",
    "Outcome",
    "accept_tracking_id",
    "classify_error",
    "configure_logging",
    "configure_run_logging",
    "current",
    "is_run_id",
    "new_run_id",
    "new_tracking_id",
    "run_log_paths",
    "shutdown_logging",
]
