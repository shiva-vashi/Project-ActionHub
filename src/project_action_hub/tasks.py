"""Tasks: every task any interface can queue, and the calls the interfaces make to run the app.

Declare a task with @REGISTRY.task(...): its name, its inputs (a pydantic model) and how it runs. The function only
wires services to an ops feature; the work itself lives in ops/.

The interfaces never touch the engine directly: they call open_app() and then the App's queue, run_here(),
wait_for(), run_worker() or backup_database(). The App's repos lists the onboarded repositories and their tasks;
queue_repo_task() queues a run of one of them (the repo-task task) and repo_progress() reads how far it got.
"""

import os
import socket
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from project_action_hub.bootstrap import (
    build_repo_catalog,
    build_repo_run_store,
    build_repo_run_tools,
    build_services,
)
from project_action_hub.core.clock import Clock
from project_action_hub.core.config import LoadedConfig, load_config
from project_action_hub.core.config.loader import CONFIG_DIR_VARIABLE, ENVIRONMENT_VARIABLE
from project_action_hub.core.db import MigrationSource, database_path
from project_action_hub.core.logging import LogContext, configure_logging, configure_run_logging
from project_action_hub.core.tasking import (
    EXIT_BUSY,
    Dispatcher,
    Engine,
    InvalidRequestError,
    RunRecord,
    SubprocessLauncher,
    TaskContext,
    TaskQueue,
    TaskRegistry,
    execute_run,
    open_engine,
)
from project_action_hub.core.tasking.locks import FileLock
from project_action_hub.ops import repo_tasks
from project_action_hub.ops.repo_tasks import RepoRunProgress, RepoTaskParams, run_repo_task
from project_action_hub.ops.reports import WordCountParams, run_word_count
from project_action_hub.services.repos import Repo, RepoCatalog, RepoTask

# What the interfaces use: the calls below, and the types they read, so they import nothing under tasks.py.
__all__ = [
    "MIGRATIONS",
    "REGISTRY",
    "REPO_TASK",
    "RUN_CLAIMED_COMMAND",
    "App",
    "Repo",
    "RepoRunProgress",
    "RepoTask",
    "backup_database",
    "child_command",
    "child_environment",
    "open_app",
    "queue_repo_task",
    "read_config",
    "repo_progress",
    "run_claimed",
    "run_here",
    "run_worker",
    "wait_for",
]

REGISTRY = TaskRegistry()

# Schema changes of features that keep their own tables, applied after the core's when the engine opens:
#     MigrationSource("<feature>", files("project_action_hub.ops.<feature>") / "migrations")
MIGRATIONS: tuple[MigrationSource, ...] = (repo_tasks.MIGRATIONS,)

REPO_TASK = "repo-task"

RUN_CLAIMED_COMMAND = "run-claimed"
WORKER_LOCK_WAIT_SECONDS = 5.0


@REGISTRY.task(
    "word-count",
    params=WordCountParams,
    help="Count the words in the input files matching a pattern and write word_counts.json",
    supports_dry_run=True,
)
def word_count(ctx: TaskContext, params: WordCountParams) -> dict[str, Any]:
    return run_word_count(ctx, build_services(ctx.config).files, params)


# One task runs every onboarded repository's tasks: the registry is fixed when a process starts, while the catalog
# changes on reload. Its own timeout is off (0): the run enforces tasks.timeout_seconds itself, so it can stop the
# repository's command along with its own process.
@REGISTRY.task(
    REPO_TASK,
    params=RepoTaskParams,
    help="Run a task of an onboarded repository: queue it with run-repo, the web UI's task forms, or the API's"
    " POST /repos/<repo>/tasks/<task>",
    supports_dry_run=True,
    timeout_seconds=0,
    internal=True,
)
def repo_task(ctx: TaskContext, params: RepoTaskParams) -> dict[str, Any]:
    return run_repo_task(ctx, params, build_repo_run_tools(ctx, params.repo))


# Running the app


@dataclass(frozen=True)
class App:
    config: LoadedConfig
    engine: Engine
    queue: TaskQueue
    repos: RepoCatalog


def read_config(
    *,
    config_dir: Path | None = None,
    environment: str | None = None,
    scope: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> LoadedConfig:
    """The config alone: no folders, database or log files are created."""
    return load_config(config_dir=config_dir, environment=environment, scope=scope, environ=environ)


def open_app(  # noqa: PLR0913 - every option is a keyword with a default
    *,
    config_dir: Path | None = None,
    environment: str | None = None,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
    console_level: str | None = None,
    configure_logs: bool = True,
    registry: TaskRegistry | None = None,
    clock: Clock | None = None,
) -> App:
    """Load the config, open the engine (runtime folders and database) and, unless told not to, start logging."""
    config = load_config(config_dir=config_dir, environment=environment, environ=environ, overrides=overrides)
    engine = open_engine(config, registry or REGISTRY, clock=clock, migrations=MIGRATIONS)
    if configure_logs:
        configure_logging(
            config.settings.logging,
            config.paths.logs_dir,
            environment=config.environment.value,
            console_level=console_level,
        )
    return App(config=config, engine=engine, queue=TaskQueue(engine), repos=build_repo_catalog(config, clock=clock))


def queue_repo_task(  # noqa: PLR0913 - one keyword per request option
    app: App,
    repo: str,
    task: str,
    inputs: Mapping[str, Any] | None = None,
    *,
    ctx: LogContext,
    priority: int | None = None,
    dry_run: bool = False,
    source: str = "",
) -> RunRecord:
    """Queue a run of the onboarded repository `repo`'s task `task`. Raises RepoNotFoundError, UnknownTaskError or
    InvalidRequestError; nothing is stored then."""
    entry = app.repos.get(repo)
    if entry.manifest is None:
        raise InvalidRequestError(f"{repo}'s manifest can't be used: {'; '.join(entry.problems)}")
    spec = entry.task(task)
    values = dict(inputs or {})
    contract = app.repos.validator()
    problems = contract.input_problems(spec.inputs, values)
    if problems:
        raise InvalidRequestError(f"Invalid inputs for {repo} {task}: {'; '.join(problems)}")
    contract.build_argv(entry.manifest, task, values, dry_run=dry_run)
    params = {"repo": repo, "task": task, "inputs": values}
    return app.queue.submit(
        REPO_TASK, params, ctx=ctx, priority=priority, dry_run=dry_run, source=source, allow_internal=True
    )


def repo_progress(app: App, run_id: str, *, log_limit: int | None = None) -> RepoRunProgress | None:
    """How far a repository task run got, or None for any other run, or one that hasn't started."""
    return build_repo_run_store(app.config, clock=app.engine.clock).get(run_id, log_limit=log_limit)


def run_here(app: App, run_id: str) -> int:
    """Run a queued run in this process now, taking its lock slots here. When the slots are taken, the run goes
    back to the queue for a worker and EXIT_BUSY is returned."""
    worker_id = f"console-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    # Holding a worker lock tells every dispatcher this run has a live owner, so none records it as abandoned.
    with FileLock(app.engine.locks.worker_lock_path(worker_id)).hold(WORKER_LOCK_WAIT_SECONDS):
        if app.engine.store.claim(run_id, worker_id=worker_id, host=socket.gethostname()) is None:
            return EXIT_BUSY
        return execute_run(app.engine, run_id, hold_slots=True)


def wait_for(app: App, run_id: str, *, timeout: float | None = None) -> RunRecord:
    """Poll until the run finishes, or `timeout` seconds pass. Returns its latest record either way."""
    deadline = None if timeout is None else time.monotonic() + timeout
    poll = app.config.settings.tasks.poll_seconds
    while True:
        record = app.engine.store.get(run_id)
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
    """Start queued runs, each in its own process, until `stop` is set. Runs still going then keep running and
    record their own result."""
    launcher = SubprocessLauncher(list(command or child_command()), env=child_environment(app.config))
    Dispatcher(engine=app.engine, launcher=launcher, log=ctx).run_forever(stop)


def run_claimed(run_id: str, *, environ: Mapping[str, str] | None = None, registry: TaskRegistry | None = None) -> int:
    """A run's own process, started by a worker: execute the run it claimed, logging to the run's files."""
    config = load_config(environ=environ)
    configure_run_logging(
        config.settings.logging,
        config.paths.logs_dir,
        run_id,
        environment=config.environment.value,
        console_level="WARNING",
    )
    engine = open_engine(config, registry or REGISTRY, migrations=MIGRATIONS)
    return execute_run(engine, run_id)


def backup_database(app: App, target: Path) -> Path:
    """Copy the database to `target` (a file, or a folder to put app-<time>.db in) while the app keeps running."""
    if target.is_dir():
        target = target / f"app-{time.strftime('%Y%m%d-%H%M%S')}.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    source = database_path(app.config.paths.metadata_dir)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    return target
