"""Web UI interface (server-rendered pages)."""

from collections.abc import Sequence

from fastapi import FastAPI

from project_action_hub import tasks
from project_action_hub.interfaces.http import check_bind
from project_action_hub.interfaces.server_cli import server_main
from project_action_hub.interfaces.web.app import create_app


def build(app: tasks.App) -> tuple[FastAPI, str, int]:
    """The web UI and where it listens. It has no sign-in, so it only listens on this machine."""
    server = app.config.settings.server
    check_bind(server, what="web UI", allow_remote=False)
    return create_app(app), server.host, server.web_port


def main(argv: Sequence[str]) -> int:
    return server_main("web", build, argv)


__all__ = ["build", "create_app", "main"]
