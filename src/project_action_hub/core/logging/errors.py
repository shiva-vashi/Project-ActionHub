"""Stable error codes, and whether an error is worth retrying.

Messages differ every time; codes don't, so dashboards can count them and the task runner can decide on a retry.
A project adds its own codes by registering a classifier, which is asked before the built-in rules:

    def quota(exc: BaseException) -> Classification | None:
        return ("quota_exceeded", True) if "quotaExceeded" in str(exc) else None

    CLASSIFIER.register(quota)
"""

from collections.abc import Callable
from enum import StrEnum

from pydantic import ValidationError

from project_action_hub.core.exceptions import ConfigError, TaskCancelledError

type Classification = tuple[str, bool]  # (error code, retryable)
type Classifier = Callable[[BaseException], Classification | None]


class ErrorCode(StrEnum):
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    AUTH = "auth"
    RATE_LIMITED = "rate_limited"
    HTTP_4XX = "http_4xx"
    HTTP_5XX = "http_5xx"
    NOT_FOUND = "not_found"
    CONFIG = "config"
    VALIDATION = "validation"
    DEPENDENCY = "dependency_missing"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"  # the run's process ended without recording a result
    UNKNOWN = "unknown"


class ErrorClassifier:
    def __init__(self) -> None:
        self._classifiers: list[Classifier] = []

    def register(self, classifier: Classifier) -> None:
        """Ask `classifier` before every one registered earlier and before the built-in rules."""
        self._classifiers.insert(0, classifier)

    def classify(self, exc: BaseException) -> Classification:
        for classifier in self._classifiers:
            result = classifier(exc)
            if result is not None:
                return result
        return builtin_classification(exc)


def builtin_classification(exc: BaseException) -> Classification:  # noqa: PLR0911 - one return per rule reads best
    status = http_status(exc)
    if status is not None:
        return classify_status(status)
    if isinstance(exc, KeyboardInterrupt):
        return ErrorCode.INTERRUPTED, False
    if isinstance(exc, TaskCancelledError):
        return ErrorCode.CANCELLED, False
    if isinstance(exc, ConfigError):
        return ErrorCode.CONFIG, False
    if isinstance(exc, ValidationError):
        return ErrorCode.VALIDATION, False
    if isinstance(exc, TimeoutError):
        return ErrorCode.TIMEOUT, True
    if isinstance(exc, ConnectionError):
        return ErrorCode.CONNECTION, True
    if isinstance(exc, FileNotFoundError):
        return ErrorCode.NOT_FOUND, False
    if isinstance(exc, ImportError):
        return ErrorCode.DEPENDENCY, False
    return ErrorCode.UNKNOWN, False


def classify_status(status: int) -> Classification:
    if status in (401, 403):
        return ErrorCode.AUTH, False
    if status == 404:  # noqa: PLR2004
        return ErrorCode.NOT_FOUND, False
    if status == 429:  # noqa: PLR2004
        return ErrorCode.RATE_LIMITED, True
    if status >= 500:  # noqa: PLR2004
        return ErrorCode.HTTP_5XX, True
    return ErrorCode.HTTP_4XX, False


def http_status(exc: BaseException) -> int | None:
    """The HTTP status an HTTP client's exception carries (`status_code`, or `response.status_code`), else None."""
    for candidate in (getattr(exc, "status_code", None), getattr(getattr(exc, "response", None), "status_code", None)):
        if isinstance(candidate, int):
            return candidate
    return None


# The app's classifier: projects register theirs on it at startup.
CLASSIFIER = ErrorClassifier()


def classify_error(exc: BaseException) -> Classification:
    return CLASSIFIER.classify(exc)
