"""Tests for main.py's dispatch, the servers' shared launcher and the HTTP helpers."""

from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi import FastAPI, Request

from helpers.app import clear_app_environment, make_config_dir
from project_action_hub import main, tasks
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
from project_action_hub.core.tasking import InvalidRequestError
from project_action_hub.interfaces import console, http, server_cli


def test_main_sends_api_and_web_to_their_servers_and_the_rest_to_the_console(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    calls: list[tuple[str, list[str]]] = []

    def recorder(name: str):  # type: ignore[no-untyped-def]
        def call(argv: Sequence[str]) -> int:
            calls.append((name, list(argv)))
            return len(calls)

        return call

    monkeypatch.setitem(main.SERVERS, "api", recorder("api"))
    monkeypatch.setitem(main.SERVERS, "web", recorder("web"))
    monkeypatch.setattr(console, "main", recorder("console"))

    # Act
    codes = [main.main(["api", "--port", "1"]), main.main(["web"]), main.main(["runs", "--json"])]

    # Assert
    assert codes == [1, 2, 3]
    assert calls == [("api", ["--port", "1"]), ("web", []), ("console", ["runs", "--json"])]


def test_run_exits_with_main_s_code(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(main, "main", lambda: 4)

    # Act / Assert
    with pytest.raises(SystemExit) as exited:
        main.run()
    assert exited.value.code == 4


def test_server_main_opens_the_app_with_overrides_and_serves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    clear_app_environment(monkeypatch)
    folder = make_config_dir(tmp_path)
    served: list[tuple[str, int]] = []
    monkeypatch.setattr(server_cli, "serve", lambda _app, host, port: served.append((host, port)))

    def build(app: tasks.App) -> tuple[FastAPI, str, int]:
        return FastAPI(), app.config.settings.server.host, 1234

    # Act
    code = server_cli.server_main("api", build, ["--config-dir", str(folder), "--host", "localhost", "--port", "9"])
    default_port = server_cli.server_main("api", build, ["--config-dir", str(folder)])

    # Assert
    assert (code, default_port) == (0, 0)
    assert served == [("localhost", 9), ("127.0.0.1", 1234)]
    from project_action_hub.core.logging import shutdown_logging  # noqa: PLC0415

    shutdown_logging()


def test_server_main_errors_return_non_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    clear_app_environment(monkeypatch)
    folder = make_config_dir(tmp_path)

    def build(app: tasks.App) -> tuple[FastAPI, str, int]:
        raise AssertionError  # pragma: no cover - never reached

    # Act
    bad_env = server_cli.server_main("web", build, ["--config-dir", str(folder), "--env", "qa"])
    bad_option = server_cli.server_main("web", build, ["--nope"])
    help_code = server_cli.server_main("web", build, ["--help"])

    # Assert
    assert (bad_env, bad_option, help_code) == (1, 2, 0)
    assert "Error:" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("host", "loopback"),
    [("127.0.0.1", True), ("::1", True), ("localhost", True), ("0.0.0.0", False), ("example.com", False)],  # noqa: S104
)
def test_is_loopback(host: str, loopback: bool) -> None:
    assert http.is_loopback(host) is loopback


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (UnknownTaskError, 404),
        (RunNotFoundError, 404),
        (RepoNotFoundError, 404),
        (OutputNotFoundError, 404),
        (ScheduleNotFoundError, 404),
        (InvalidRunStateError, 409),
        (InvalidRequestError, 422),
        (ConfigError, 422),
        (RepoCatalogError, 503),
        (AppError, 400),
    ],
)
def test_error_status(error: type[AppError], status: int) -> None:
    assert http.error_status(error("wrong")) == status


def test_request_log_outside_the_middleware_starts_a_new_context() -> None:
    # Arrange
    request = Request({"type": "http", "state": {}})

    # Act / Assert
    assert http.request_log(request).tracking_id.startswith("trk-")


def test_python_dash_m_runs_main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    import runpy  # noqa: PLC0415
    import sys  # noqa: PLC0415

    monkeypatch.setattr(sys, "argv", ["project_action_hub", "--help"])

    # Act
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("project_action_hub", run_name="__main__")

    # Assert
    assert exited.value.code == 0
    assert "Usage" in capsys.readouterr().out


@pytest.mark.parametrize("server", ["api", "web"])
def test_server_help_exits_cleanly(server: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main.main([server, "--help"]) == 0
    assert f"project-action-hub {server}" in capsys.readouterr().out
