"""Tasks: every task any interface can queue, and the calls the interfaces make to run the app.

Declare a task with @REGISTRY.task(...): its name, its inputs (a pydantic model) and how it runs. The function only
wires services to an ops feature; the work itself lives in ops/.

The interfaces never touch the engine directly: they call open_app() and then the App's queue, run_here(),
wait_for(), run_worker() or backup_database(). The App's repos lists the onboarded repositories and their tasks;
queue_repo_task() queues a run of one of them (the repo-task task), repo_progress() reads how far it got, and
repo_output_tail() and repo_output_text() read what its command printed. repo_runs(), last_repo_runs() and
last_task_runs() find a repository's latest runs, queued ones included. worker_count() says whether queued runs will
start, and an interface calls record_dead_runs() before it reads runs, so none that died shows as running.
send_test_alerts() needs only the config, from read_config().
"""

import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from project_action_hub.bootstrap import (
    WEBHOOK_TIMEOUT_SECONDS,
    build_alert_delivery,
    build_repo_catalog,
    build_repo_run_store,
    build_repo_run_tools,
    build_webhook_sender,
)
from project_action_hub.core.clock import Clock
from project_action_hub.core.config import LoadedConfig, load_config
from project_action_hub.core.config.loader import CONFIG_DIR_VARIABLE, DEFAULT_ENVIRONMENT, ENVIRONMENT_VARIABLE
from project_action_hub.core.db import MigrationSource, database_path
from project_action_hub.core.exceptions import ConfigError, OutputNotFoundError
from project_action_hub.core.logging import LogContext, configure_logging, configure_run_logging
from project_action_hub.core.tasking import (
    EXIT_BUSY,
    Dispatcher,
    Engine,
    InvalidRequestError,
    RunRecord,
    RunStatus,
    SubprocessLauncher,
    TaskContext,
    TaskQueue,
    TaskRegistry,
    execute_run,
    open_engine,
    reconcile_orphans,
)
from project_action_hub.core.tasking.locks import CONSOLE_WORKER_PREFIX, WORKER_LOCK_WAIT_SECONDS, FileLock
from project_action_hub.ops import repo_tasks
from project_action_hub.ops.alerts import AlertTestResult, send_test
from project_action_hub.ops.repo_tasks import (
    REPO_TASK,
    OutputStream,
    RepoRunProgress,
    RepoTaskParams,
    output_tail,
    output_text,
    run_repo_task,
)
from project_action_hub.services.files import TextTail
from project_action_hub.services.repos import Repo, RepoCatalog, RepoTask

# What the interfaces use: the calls below, and the types they read, so they import nothing under tasks.py.
__all__ = [
    "MIGRATIONS",
    "REGISTRY",
    "REPO_TASK",
    "RUN_CLAIMED_COMMAND",
    "AlertTestResult",
    "App",
    "OutputStream",
    "Repo",
    "RepoRunProgress",
    "RepoTask",
    "TextTail",
    "backup_database",
    "child_command",
    "child_environment",
    "last_repo_runs",
    "last_task_runs",
    "open_app",
    "queue_repo_task",
    "read_config",
    "record_dead_runs",
    "repo_output_tail",
    "repo_output_text",
    "repo_progress",
    "repo_runs",
    "run_claimed",
    "run_here",
    "run_worker",
    "send_test_alerts",
    "wait_for",
    "worker_command",
    "worker_count",
]

REGISTRY = TaskRegistry()

# Schema changes of features that keep their own tables, applied after the core's when the engine opens:
#     MigrationSource("<feature>", files("project_action_hub.ops.<feature>") / "migrations")
MIGRATIONS: tuple[MigrationSource, ...] = (repo_tasks.MIGRATIONS,)

RUN_CLAIMED_COMMAND = "run-claimed"
RUN_START_SECONDS = 30.0  # a claimed run's process may take this long to start before record_dead_runs() gives it up
OUTPUT_TAIL_LINES, OUTPUT_TAIL_BYTES = 200, 64 * 1024  # how much of an output file repo_output_tail() reads


# One task runs every onboarded repository's tasks: the registry is fixed when a process starts, while the catalog
# changes on reload. Its own timeout is off (0): the run enforces the repository task's timeout itself, so it can stop
# the repository's command along with its own process, and so the worker, which would retry it, never times it out.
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
    InvalidRequestError; nothing is stored then. Runs of the repository's exclusive tasks share a lock key, so a
    queued one takes no slot while another is running. The run may start tasks.max_attempts times, or as often as the
    task declares when that's more; whether a failure uses them is decided when it happens (ops.repo_tasks.runner)."""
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
        REPO_TASK,
        params,
        ctx=ctx,
        priority=priority,
        dry_run=dry_run,
        source=source,
        lock_key=f"repo:{repo}" if spec.exclusive else "",
        max_attempts=max(app.config.settings.tasks.max_attempts, spec.retry.max_attempts or 0),
        allow_internal=True,
    )


def repo_progress(app: App, run_id: str, *, log_limit: int | None = None) -> RepoRunProgress | None:
    """How far a repository task run got, or None for any other run, or one that hasn't started."""
    return build_repo_run_store(app.config, clock=app.engine.clock).get(run_id, log_limit=log_limit)


def repo_runs(
    app: App, repo: str, task: str | None = None, *, statuses: Collection[RunStatus] = (), limit: int
) -> list[RunRecord]:
    """The latest runs of the repository `repo`, or of its task `task`, newest first: queued and running ones too,
    unless `statuses` names the ones wanted. The repository needn't be onboarded any more."""
    return build_repo_run_store(app.config, clock=app.engine.clock).runs(repo, task, statuses=statuses, limit=limit)


def last_repo_runs(app: App, repos: Sequence[str]) -> dict[str, RunRecord]:
    """Repository → its latest run, whatever its status. One without runs is left out."""
    return build_repo_run_store(app.config, clock=app.engine.clock).last_by_repo(repos)


def last_task_runs(app: App, repo: str, repo_tasks: Sequence[str]) -> dict[str, RunRecord]:
    """Task → its latest run, whatever its status, for the given tasks of `repo`. One without runs is left out."""
    return build_repo_run_store(app.config, clock=app.engine.clock).last_by_task(repo, repo_tasks)


def repo_output_tail(
    app: App,
    run: RunRecord,
    stream: OutputStream,
    *,
    max_lines: int = OUTPUT_TAIL_LINES,
    max_bytes: int = OUTPUT_TAIL_BYTES,
) -> TextTail:
    """The end of what a repository task run's command printed so far. Raises OutputNotFoundError for any other run,
    or when there's no file."""
    return output_tail(_repo_run_dir(app, run), stream, max_lines=max_lines, max_bytes=max_bytes)


def repo_output_text(app: App, run: RunRecord, stream: OutputStream) -> Iterator[str]:
    """Everything a repository task run's command printed so far, in chunks. Raises like repo_output_tail()."""
    return output_text(_repo_run_dir(app, run), stream)


def _repo_run_dir(app: App, run: RunRecord) -> Path:
    """The run's output folder. It takes the stored run, so its path never comes from what a caller typed."""
    if run.task != REPO_TASK:
        raise OutputNotFoundError(f"Run {run.run_id} isn't a repository task run, so it has no output files")
    return app.config.paths.output_dir / run.run_id


def worker_count(app: App) -> int:
    """How many workers are running now. Console `--now` runs don't count: they start no queued run."""
    return app.engine.locks.live_workers()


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
        reconcile_orphans(app.engine, ctx, starting_seconds=RUN_START_SECONDS)
    except sqlite3.OperationalError as exc:
        ctx.warning(f"Couldn't check for dead runs: {exc}", "task.reconcile")


def run_here(app: App, run_id: str) -> int:
    """Run a queued run in this process now, taking its lock slots here. When the slots are taken, or
    a running run holds its lock key, the run stays queued for a worker and EXIT_BUSY is returned."""
    worker_id = f"{CONSOLE_WORKER_PREFIX}{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    # Holding a worker lock tells every dispatcher this run has a live owner, so none records it as abandoned.
    with FileLock(app.engine.locks.worker_lock_path(worker_id)).hold(WORKER_LOCK_WAIT_SECONDS):
        # With no worker running, nothing else frees the lock key of a run that died.
        reconcile_orphans(app.engine, LogContext.start(), worker_id=worker_id)
        if app.engine.store.claim(run_id, worker_id=worker_id, host=socket.gethostname()) is None:
            return EXIT_BUSY
        return execute_run(app.engine, run_id, hold_slots=True)


def wait_for(app: App, run_id: str, *, timeout: float | None = None) -> RunRecord:
    """Poll until the run finishes, dies with its worker, or `timeout` seconds pass. Returns its latest record."""
    ctx = LogContext.start()
    deadline = None if timeout is None else time.monotonic() + timeout
    poll = app.config.settings.tasks.poll_seconds
    while True:
        record_dead_runs(app, ctx)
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
    """Start queued runs, each in its own process, and send the alerts of runs that ended, until `stop` is set. Runs
    still going then keep running and record their own result."""
    launcher = SubprocessLauncher(list(command or child_command()), env=child_environment(app.config))
    alerts = build_alert_delivery(app.config, log=ctx, clock=app.engine.clock)
    try:
        Dispatcher(engine=app.engine, launcher=launcher, log=ctx, on_tick=(alerts.tick,)).run_forever(stop)
    finally:
        alerts.stop(WEBHOOK_TIMEOUT_SECONDS)


def send_test_alerts(config: LoadedConfig) -> list[AlertTestResult]:
    """Send a test message to every enabled alert service now, without a worker. Raises ConfigError when none is."""
    webhooks = config.settings.alerts.webhooks
    if not webhooks:
        raise ConfigError("No alerts are enabled: set alerts.discord.enabled or alerts.slack.enabled")
    return send_test(webhooks, build_webhook_sender())


def run_claimed(run_id: str, *, environ: Mapping[str, str] | None = None, registry: TaskRegistry | None = None) -> int:
    """A run's own process, started by a worker: execute the run it claimed, logging to the run's files."""
    config = load_config(environ=environ)
    configure_run_logging(
        config.settings.logging,
        config.paths.logs_dir,
        run_id,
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
