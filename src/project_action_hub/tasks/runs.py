"""Workers and the runs they start: a run in this process or in its own, waiting for one, and recording dead ones."""

import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

from project_action_hub.bootstrap import WEBHOOK_TIMEOUT_SECONDS, build_alert_delivery
from project_action_hub.core.config import LoadedConfig, load_config
from project_action_hub.core.config.loader import CONFIG_DIR_VARIABLE, DEFAULT_ENVIRONMENT, ENVIRONMENT_VARIABLE
from project_action_hub.core.exceptions import StorageUnavailableError
from project_action_hub.core.logging import LogContext, configure_run_logging
from project_action_hub.core.tasking import (
    EXIT_BUSY,
    Dispatcher,
    RunRecord,
    SubprocessLauncher,
    TaskRegistry,
    execute_run,
    open_engine,
    reconcile_orphans,
    scope_loader,
)
from project_action_hub.core.tasking.locks import CONSOLE_WORKER_PREFIX, WORKER_LOCK_WAIT_SECONDS, FileLock
from project_action_hub.tasks import declarations
from project_action_hub.tasks.app import App, internals
from project_action_hub.tasks.scheduling import build_schedule_queuer

RUN_CLAIMED_COMMAND = "run-claimed"
RUN_START_SECONDS = 30.0  # a claimed run's process may take this long to start before record_dead_runs() gives it up
SCHEDULE_STOP_SECONDS = 10.0  # a stopping worker gives the schedule it's queueing this long


def worker_count(app: App) -> int:
    """How many workers are running now. Console `--now` runs don't count: they start no queued run."""
    return internals(app).engine.locks.live_workers()


def worker_command(app: App) -> str:
    """The command that starts a worker for this app's config, to run in ActionHub's folder."""
    options: list[str] = []
    if app.config.environment is not DEFAULT_ENVIRONMENT:
        options += ["--env", app.config.environment.value]
    if app.config.config_dir != (Path.cwd() / "configs").resolve():
        options += ["--config-dir", str(app.config.config_dir)]
    return subprocess.list2cmdline(["uv", "run", "python", "-m", "project_action_hub", *options, "worker"])


def record_dead_runs(app: App, ctx: LogContext) -> None:
    """Record running runs whose worker and process are both gone as abandoned, as a worker would. Call it before
    reading runs: it's one small query when nothing runs, and repeating it changes nothing. A database too busy to
    record it is logged, not raised: the next read tries again."""
    try:
        reconcile_orphans(internals(app).engine, ctx, starting_seconds=RUN_START_SECONDS)
    except StorageUnavailableError as exc:
        ctx.warning(f"Couldn't check for dead runs: {exc}", "task.reconcile")


def run_here(app: App, run_id: str) -> int:
    """Run a queued run in this process now, taking its lock slots here. When the slots are taken, or
    a running run holds its lock key, the run stays queued for a worker and EXIT_BUSY is returned."""
    worker_id = f"{CONSOLE_WORKER_PREFIX}{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    engine = internals(app).engine
    # Holding a worker lock tells every dispatcher this run has a live owner, so none records it as abandoned.
    with FileLock(engine.locks.worker_lock_path(worker_id)).hold(WORKER_LOCK_WAIT_SECONDS):
        # With no worker running, nothing else frees the lock key of a run that died.
        reconcile_orphans(engine, LogContext.start(), worker_id=worker_id)
        if engine.store.claim(run_id, worker_id=worker_id, host=socket.gethostname()) is None:
            return EXIT_BUSY
        return execute_run(engine, run_id, hold_slots=True)


def wait_for(app: App, run_id: str, *, timeout: float | None = None) -> RunRecord:
    """Poll until the run finishes, dies with its worker, or `timeout` seconds pass. Returns its latest record."""
    ctx = LogContext.start()
    deadline = None if timeout is None else time.monotonic() + timeout
    poll = app.config.settings.tasks.poll_seconds
    while True:
        record_dead_runs(app, ctx)
        record = app.queue.get(run_id)
        if record.finished or (deadline is not None and time.monotonic() >= deadline):
            return record
        time.sleep(poll)


def child_command() -> list[str]:
    """How a worker starts a run's process; the run ID is appended."""
    return [sys.executable, "-m", "project_action_hub", RUN_CLAIMED_COMMAND]


def child_environment(config: LoadedConfig, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The worker's environment, pinned to the config folder and environment the worker loaded."""
    env = dict(os.environ if environ is None else environ)
    env[CONFIG_DIR_VARIABLE] = str(config.config_dir)
    env[ENVIRONMENT_VARIABLE] = config.environment.value
    return env


def run_worker(app: App, stop: threading.Event, *, ctx: LogContext, command: Sequence[str] | None = None) -> None:
    """Queue the runs of due schedules, start queued runs, each in its own process, and send the alerts of runs that
    ended, until `stop` is set. Runs still going then keep running and record their own result."""
    engine = internals(app).engine
    launcher = SubprocessLauncher(list(command or child_command()), env=child_environment(app.config))
    alerts = build_alert_delivery(app.config, log=ctx, clock=engine.clock)
    due = build_schedule_queuer(app, ctx)
    try:
        Dispatcher(engine=engine, launcher=launcher, log=ctx, on_tick=(due.tick, alerts.tick)).run_forever(stop)
    finally:
        due.stop(SCHEDULE_STOP_SECONDS)
        alerts.stop(WEBHOOK_TIMEOUT_SECONDS)


def run_claimed(run_id: str, *, environ: Mapping[str, str] | None = None, registry: TaskRegistry | None = None) -> int:
    """A run's own process, started by a worker: execute the run it claimed, logging to the run's files."""
    config = load_config(environ=environ)
    configure_run_logging(
        config.settings.logging,
        config.paths.logs_dir,
        run_id,
        console_level="WARNING",
    )
    engine = open_engine(
        config,
        registry or declarations.REGISTRY,
        migrations=declarations.MIGRATIONS,
        load_scope=scope_loader(config, environ=environ),
    )
    return execute_run(engine, run_id)
