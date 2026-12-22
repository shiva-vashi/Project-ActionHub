"""Where the API and the web UI may listen, and starting to."""

import ipaddress

import uvicorn
from fastapi import FastAPI

from project_action_hub.core.config import ServerSettings
from project_action_hub.core.exceptions import ConfigError


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_bind(server: ServerSettings, *, what: str) -> None:
    """Refuse to listen beyond this machine."""
    if not is_loopback(server.host):
        raise ConfigError(f"The {what} only listens on this machine; server.host is {server.host!r}")


def serve(app: FastAPI, host: str, port: int) -> None:  # pragma: no cover - blocks until stopped
    uvicorn.run(app, host=host, port=port, log_config=None)
