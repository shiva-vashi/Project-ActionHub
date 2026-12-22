"""What the API and the web UI share: request tracking, the Host check, plain-text answers, and starting the server.

Every request gets a LogContext: the caller's X-Tracking-ID (or X-Request-ID) when it's valid, else a new ID. The
response carries it back in X-Tracking-ID, and one http.request event logs the method, path, status and duration.
"""

import ipaddress
import time
from collections.abc import Awaitable, Callable, Iterator

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from project_action_hub.core.config import ServerSettings
from project_action_hub.core.exceptions import ConfigError
from project_action_hub.core.logging import Category, LogContext, Outcome

TRACKING_HEADER = "X-Tracking-ID"
INCOMING_HEADERS = ("x-tracking-id", "x-request-id")
SERVER_ERROR = 500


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
