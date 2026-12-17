"""Tests for error codes and retry classification."""

import pytest
from pydantic import BaseModel, ValidationError

from project_action_hub.core.exceptions import ConfigError
from project_action_hub.core.logging import ErrorClassifier, ErrorCode, classify_error
from project_action_hub.core.logging.errors import Classification, http_status


class HttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status_code = status


class Response:
    def __init__(self, status: int) -> None:
        self.status_code = status


class ClientError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__("client error")
        self.response = Response(status)


def validation_error() -> ValidationError:
    class Model(BaseModel):
        number: int

    try:
        Model.model_validate({"number": "x"})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a ValidationError")  # pragma: no cover


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (KeyboardInterrupt(), (ErrorCode.INTERRUPTED, False)),
        (ConfigError("bad"), (ErrorCode.CONFIG, False)),
        (TimeoutError(), (ErrorCode.TIMEOUT, True)),
        (ConnectionRefusedError(), (ErrorCode.CONNECTION, True)),
        (FileNotFoundError(), (ErrorCode.NOT_FOUND, False)),
        (ModuleNotFoundError("torch"), (ErrorCode.DEPENDENCY, False)),
        (ValueError("x"), (ErrorCode.UNKNOWN, False)),
        (HttpError(401), (ErrorCode.AUTH, False)),
        (HttpError(403), (ErrorCode.AUTH, False)),
        (HttpError(404), (ErrorCode.NOT_FOUND, False)),
        (HttpError(429), (ErrorCode.RATE_LIMITED, True)),
        (HttpError(400), (ErrorCode.HTTP_4XX, False)),
        (HttpError(503), (ErrorCode.HTTP_5XX, True)),
        (ClientError(502), (ErrorCode.HTTP_5XX, True)),
    ],
)
def test_classify_error_builtin_rules_return_code_and_retryable(exc: BaseException, expected: Classification) -> None:
    # Act
    result = classify_error(exc)

    # Assert
    assert result == expected


def test_classify_error_pydantic_validation_error_is_validation() -> None:
    assert classify_error(validation_error()) == (ErrorCode.VALIDATION, False)


def test_http_status_non_int_status_is_ignored() -> None:
    # Arrange
    exc = HttpError(500)
    exc.status_code = "500"  # type: ignore[assignment]  # some clients use strings: not trusted

    # Act / Assert
    assert http_status(exc) is None


def test_register_project_classifier_is_asked_first_and_newest_wins() -> None:
    # Arrange
    classifier = ErrorClassifier()
    classifier.register(lambda exc: ("quota_exceeded", True) if "quota" in str(exc) else None)
    classifier.register(lambda exc: ("cuda_oom", True) if "out of memory" in str(exc) else None)

    # Act / Assert
    assert classifier.classify(RuntimeError("quota hit")) == ("quota_exceeded", True)
    assert classifier.classify(RuntimeError("CUDA out of memory")) == ("cuda_oom", True)
    assert classifier.classify(TimeoutError()) == (ErrorCode.TIMEOUT, True)
