"""An engine on a temporary folder, with a registry of small test tasks."""

import os
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from helpers.clock import FakeClock
from helpers.config import base_config, write_config_dir
from project_action_hub.core.config import load_config
from project_action_hub.core.db import database_path
from project_action_hub.core.exceptions import TaskCancelledError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import Engine, RunRecord, RunSubmitter, TaskContext, TaskRegistry, open_engine
from project_action_hub.core.tasking.store import RunStore


class EchoParams(BaseModel):
    text: str
    times: int = 1


class WaitParams(BaseModel):
    seconds: float = 5.0


def build_registry() -> TaskRegistry:
    tasks = TaskRegistry()

    @tasks.task("echo", params=EchoParams, help="Return the text", supports_dry_run=True)
    def echo(ctx: TaskContext, params: EchoParams) -> dict[str, Any]:
        (ctx.output_dir / "echo.txt").write_text(params.text * params.times, encoding="utf-8")
        return {"text": params.text * params.times, "dry_run": ctx.dry_run}

    @tasks.task("fail", help="Raise a permanent error")
    def fail(ctx: TaskContext, params: BaseModel) -> None:
        raise ValueError("broken input")

    @tasks.task("flaky", help="Raise a retryable error", max_attempts=2)
    def flaky(ctx: TaskContext, params: BaseModel) -> None:
        raise TimeoutError("upstream slow")

    @tasks.task("steps", help="Two steps, then a third that fails")
    def steps(ctx: TaskContext, params: BaseModel) -> None:
        with ctx.step("download"):
            pass
        with ctx.step("save"):
            pass
        with ctx.step("publish"):
            raise ConnectionError("refused")

    @tasks.task("wait", params=WaitParams, help="Wait, checking for a cancel", timeout_seconds=30)
    def wait(ctx: TaskContext, params: WaitParams) -> str:
        deadline = time.monotonic() + params.seconds
        while time.monotonic() < deadline:
            ctx.check_cancelled()
            time.sleep(0.02)
        return "waited"

    @tasks.task("cancel-me", help="Cancel itself between steps")
    def cancel_me(ctx: TaskContext, params: BaseModel) -> None:
        with ctx.step("first"):
            store = RunStore(database_path(ctx.config.paths.metadata_dir), ctx.clock)  # as another process would
            store.request_cancel(ctx.run.run_id)
        with ctx.step("never"):  # pragma: no cover - the step check stops the run first
            pass

    @tasks.task("stop-inside", help="Raise a cancel inside a step")
    def stop_inside(ctx: TaskContext, params: BaseModel) -> None:
        with ctx.step("only"):
            raise TaskCancelledError("stop")

    @tasks.task("big", help="Needs every slot", exclusive=True)
    def big(ctx: TaskContext, params: BaseModel) -> str:
        return "big"

    @tasks.task("per-scope", help="Runs for one scope", needs_scope=True)
    def per_scope(ctx: TaskContext, params: BaseModel) -> str:
        return ctx.config.settings.app.name

    @tasks.task("interrupt", help="Behave like Ctrl+C")
    def interrupt(ctx: TaskContext, params: BaseModel) -> None:
        raise KeyboardInterrupt

    @tasks.task("crash", help="End the process without recording anything")
    def crash(ctx: TaskContext, params: BaseModel) -> None:  # pragma: no cover - runs in a child process
        os._exit(7)

    return tasks


def make_engine(
    tmp_path: Path,
    *,
    registry: TaskRegistry | None = None,
    clock: FakeClock | None = None,
    scopes: dict[str, object] | None = None,
    **tasks_settings: object,
) -> Engine:
    """An engine whose config folder, database and runtime folders are all under tmp_path."""
    base = base_config()
    base["tasks"].update(tasks_settings)
    files = {f"scopes/{name}.json": content for name, content in (scopes or {}).items()}
    folder = write_config_dir(tmp_path, files, base=base)
    config = load_config(config_dir=folder, environ={})
    return open_engine(config, registry or build_registry(), clock=clock or FakeClock())


def submit(engine: Engine, task: str, params: dict[str, Any] | None = None, **options: Any) -> RunRecord:
    return RunSubmitter(engine).submit(task, params, ctx=LogContext.start("trk-test"), **options)


def claim(engine: Engine, run: RunRecord, worker_id: str = "worker-test") -> RunRecord:
    claimed = engine.store.claim(run.run_id, worker_id=worker_id, host="host")
    assert claimed is not None
    return claimed
