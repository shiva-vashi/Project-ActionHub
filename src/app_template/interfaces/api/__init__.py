"""HTTP API interface (JSON)."""

from collections.abc import Sequence

from fastapi import FastAPI

from app_template import tasks
from app_template.core.exceptions import ConfigError
from app_template.interfaces.api.app import create_app
from app_template.interfaces.http import is_loopback
from app_template.interfaces.server_cli import server_main


def build(app: tasks.App) -> tuple[FastAPI, str, int]:
    """The API and where it listens. Listening beyond this machine needs server.api_token."""
    server = app.config.settings.server
    if not is_loopback(server.host) and not server.api_token:
        raise ConfigError(
            f"server.host is {server.host!r}: set APP__SERVER__API_TOKEN before listening beyond this machine"
        )
    return create_app(app), server.host, server.api_port


def main(argv: Sequence[str]) -> int:
    return server_main("api", build, argv)


__all__ = ["build", "create_app", "main"]
