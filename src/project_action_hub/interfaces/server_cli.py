"""The options the API and web servers share: `project-action-hub api|web [--env] [--config-dir] [--host] [--port]`."""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated

import typer
from fastapi import FastAPI

from project_action_hub import tasks
from project_action_hub.interfaces.command_line import exit_code
from project_action_hub.interfaces.listening import serve

type Build = Callable[[tasks.App], tuple[FastAPI, str, int]]


def server_main(name: str, build: Build, argv: Sequence[str]) -> int:
    """Parse the options, open the app, `build` the ASGI app and its bind address, and serve until stopped."""
    command = typer.Typer(add_completion=False)

    @command.command(help=f"Start the {name} server.")
    def start(
        env: Annotated[str | None, typer.Option("--env", help="dev, stage or prod")] = None,
        config_dir: Annotated[Path | None, typer.Option("--config-dir", help="Config folder")] = None,
        host: Annotated[str | None, typer.Option(help="Override server.host")] = None,
        port: Annotated[int | None, typer.Option(help="Override the port")] = None,
    ) -> None:
        overrides = {"server.host": host} if host else {}
        app = tasks.open_app(config_dir=config_dir, environment=env, overrides=overrides)
        asgi, bind_host, bind_port = build(app)
        serve(asgi, bind_host, port or bind_port)

    return exit_code(lambda: command(args=list(argv), prog_name=f"project-action-hub {name}", standalone_mode=False))
