"""Logging: the LogContext every method receives, structured events, error codes, and the log handlers."""

from app_template.core.logging.context import (
    LogContext,
    accept_tracking_id,
    current,
    new_run_id,
    new_tracking_id,
)
from app_template.core.logging.errors import CLASSIFIER, ErrorClassifier, ErrorCode, classify_error
from app_template.core.logging.events import Category, ErrorInfo, LogEvent, Outcome
from app_template.core.logging.setup import configure_logging, configure_run_logging, run_log_paths, shutdown_logging

__all__ = [
    "CLASSIFIER",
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
    "new_run_id",
    "new_tracking_id",
    "run_log_paths",
    "shutdown_logging",
]
