"""An App (tasks.open_app) on a temporary config folder, and the app's tasks plus the sample task tests queue."""

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field

from helpers.config import base_config, write_config_dir
from project_action_hub import tasks
from project_action_hub.core.clock import Clock
from project_action_hub.core.tasking import RunRecord, TaskContext, TaskRegistry
from project_action_hub.core.tasking.locks import FileLock
from project_action_hub.tasks import declarations
from project_action_hub.tasks.app import internals

SAMPLE_TASK = "greet"
GREETING_FILE = "greeting.txt"


class GreetParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="world", min_length=1, description="Who to greet")


def app_registry() -> TaskRegistry:
    """The app's own tasks plus greet: a public task with one optional input, a tracked step and a dry run, for the
    tests that need a task to queue (the app itself has only the internal repo-task)."""
    registry = TaskRegistry()
    for spec in tasks.REGISTRY.all():
        registry.add(spec)

    @registry.task(SAMPLE_TASK, params=GreetParams, help="Greet someone and write greeting.txt", supports_dry_run=True)
    def greet(ctx: TaskContext, params: GreetParams) -> dict[str, Any]:
        greeting = f"hello {params.name}"
        with ctx.step("write") as log:
            if not ctx.dry_run:
                (ctx.output_dir / GREETING_FILE).write_text(greeting, encoding="utf-8")
                log.add(file=GREETING_FILE)
        return {"greeting": greeting}

    return registry


def use_registry(monkeypatch: pytest.MonkeyPatch, registry: TaskRegistry) -> None:
    """Make `registry` the app's own for this test: where tasks opens an app or runs a claimed run, and as the name the
    interfaces read."""
    monkeypatch.setattr(declarations, "REGISTRY", registry)
    monkeypatch.setattr(tasks, "REGISTRY", registry)


def make_config_dir(tmp_path: Path, *, server: dict[str, object] | None = None, **tasks_settings: object) -> Path:
    base = base_config()
    base["tasks"].update(tasks_settings)
    base["server"].update(server or {})
    return write_config_dir(tmp_path, base=base)


def make_app(
    tmp_path: Path,
    *,
    registry: TaskRegistry | None = None,
    server: dict[str, object] | None = None,
    clock: Clock | None = None,
    **tasks_settings: object,
) -> tasks.App:
    """`server` values go in config.json, except api_token: it's a secret, so it comes from APP__SERVER__API_TOKEN."""
    settings = dict(server or {})
    token = settings.pop("api_token", None)
    environ = {} if token is None else {"APP__SERVER__API_TOKEN": str(token)}
    folder = make_config_dir(tmp_path, server=settings, **tasks_settings)
    return tasks.open_app(config_dir=folder, environ=environ, configure_logs=False, registry=registry, clock=clock)


def clear_app_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("APP_ENV", "APP_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)


def write_output(app: tasks.App, run_id: str, *, stdout: bytes | None = None, stderr: bytes | None = None) -> Path:
    """Put the given output files in the run's folder, as its command would leave them. Returns the folder."""
    folder = app.config.paths.output_dir / run_id
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in (("stdout.txt", stdout), ("stderr.txt", stderr)):
        if data is not None:
            (folder / name).write_bytes(data)
    return folder


def dead_run(app: tasks.App, run: RunRecord) -> str:
    """Leave the queued `run` as a killed worker does: running, its process started, both gone. Returns its ID."""
    internals(app).engine.store.claim(run.run_id, worker_id="w-dead", host="secret-host")
    internals(app).engine.store.set_pid(run.run_id, 4242)
    return run.run_id


def running_worker(app: tasks.App, worker_id: str = "w-live") -> AbstractContextManager[FileLock]:
    """Hold a worker's lock for the block, as a running worker does."""
    return FileLock(internals(app).engine.locks.worker_lock_path(worker_id)).hold(5)
