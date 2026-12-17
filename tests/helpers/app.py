"""An App (tasks.open_app) on a temporary config folder, with input files for the word-count task."""

from pathlib import Path

import pytest

from helpers.config import base_config, write_config_dir
from project_action_hub import tasks
from project_action_hub.core.tasking import TaskRegistry


def make_config_dir(tmp_path: Path, *, server: dict[str, object] | None = None, **tasks_settings: object) -> Path:
    base = base_config()
    base["tasks"].update(tasks_settings)
    base["server"].update(server or {})
    folder = write_config_dir(tmp_path, base=base)
    inputs = tmp_path / "var" / "input"
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / "a.txt").write_text("one two three", encoding="utf-8")
    (inputs / "b.txt").write_text("four five", encoding="utf-8")
    return folder


def make_app(
    tmp_path: Path,
    *,
    registry: TaskRegistry | None = None,
    server: dict[str, object] | None = None,
    **tasks_settings: object,
) -> tasks.App:
    """`server` values go in config.json, except api_token: it's a secret, so it comes from APP__SERVER__API_TOKEN."""
    settings = dict(server or {})
    token = settings.pop("api_token", None)
    environ = {} if token is None else {"APP__SERVER__API_TOKEN": str(token)}
    folder = make_config_dir(tmp_path, server=settings, **tasks_settings)
    return tasks.open_app(config_dir=folder, environ=environ, configure_logs=False, registry=registry)


def clear_app_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("APP_ENV", "APP_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
