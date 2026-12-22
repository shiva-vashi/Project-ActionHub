"""What the API and the web UI share: request tracking, the Host check, an error's status, plain-text answers,
and starting the server.

Every request gets a LogContext: the caller's X-Tracking-ID (or X-Request-ID) when it's valid, else a new ID. The
response carries it back in X-Tracking-ID, and one http.request event logs the method, path, status and duration.
"""

import ipaddress
import time
from collections.abc import Awaitable, Callable, Iterator

import uvicorn
from fastapi import FastAPI, Request, Response, status
from fastapi.responses import StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from project_action_hub.core.config import ServerSettings
from project_action_hub.core.exceptions import (
    AppError,
    ConfigError,
    InvalidRunStateError,
    OutputNotFoundError,
    RepoCatalogError,
    RepoNotFoundError,
    RunNotFoundError,
    ScheduleNotFoundError,
    UnknownTaskError,
)
from project_action_hub.core.logging import Category, LogContext, Outcome
from project_action_hub.core.tasking import InvalidRequestError

TRACKING_HEADER = "X-Tracking-ID"
INCOMING_HEADERS = ("x-tracking-id", "x-request-id")
SERVER_ERROR = 500
ERROR_STATUS: dict[type[AppError], int] = {
    UnknownTaskError: status.HTTP_404_NOT_FOUND,
    RunNotFoundError: status.HTTP_404_NOT_FOUND,
    RepoNotFoundError: status.HTTP_404_NOT_FOUND,
    OutputNotFoundError: status.HTTP_404_NOT_FOUND,
    ScheduleNotFoundError: status.HTTP_404_NOT_FOUND,
    RepoCatalogError: status.HTTP_503_SERVICE_UNAVAILABLE,
    InvalidRunStateError: status.HTTP_409_CONFLICT,
    InvalidRequestError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ConfigError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


def add_common_middleware(app: FastAPI, server: ServerSettings, *, operation: str) -> None:
    """The Host check, then request tracking around it (so refused requests are logged too)."""
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(server.allowed_hosts))

    @app.middleware("http")
    async def track(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = next((request.headers[name] for name in INCOMING_HEADERS if name in request.headers), None)
        log = LogContext.start(incoming)
        request.state.log = log
        started = time.perf_counter()
        status = SERVER_ERROR
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers[TRACKING_HEADER] = log.tracking_id
            return response
        finally:
            event = log.new_event(
                Category.HTTP,
                operation,
                message=f"{request.method} {request.url.path} {status}",
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                outcome=Outcome.FAILURE if status >= SERVER_ERROR else Outcome.SUCCESS,
                metadata={"method": request.method, "path": request.url.path, "status": status},
            )
            log.send(event)


def request_log(request: Request) -> LogContext:
    log = getattr(request.state, "log", None)
    return log if isinstance(log, LogContext) else LogContext.start()


def error_status(exc: AppError) -> int:
    """The status an error the app raised on purpose is answered with: 400 unless ERROR_STATUS has its type."""
    return next((code for kind, code in ERROR_STATUS.items() if isinstance(exc, kind)), status.HTTP_400_BAD_REQUEST)


def plain_text(chunks: Iterator[str]) -> StreamingResponse:
    """Untrusted text, streamed as text/plain in UTF-8. The browser is told not to guess another type from it."""
    return StreamingResponse(chunks, media_type="text/plain", headers={"X-Content-Type-Options": "nosniff"})


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_bind(server: ServerSettings, *, what: str, allow_remote: bool) -> None:
    """Refuse to listen beyond this machine unless `allow_remote`."""
    if not allow_remote and not is_loopback(server.host):
        raise ConfigError(f"The {what} only listens on this machine; server.host is {server.host!r}")


def serve(app: FastAPI, host: str, port: int) -> None:  # pragma: no cover - blocks until stopped
    uvicorn.run(app, host=host, port=port, log_config=None)
