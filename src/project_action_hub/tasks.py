"""Tasks: every task any interface can queue, and the calls the interfaces make to run the app.

Declare a task with @REGISTRY.task(...): its name, its inputs (a pydantic model) and how it runs. The function only
wires services to an ops feature; the work itself lives in ops/.

The interfaces never touch the engine directly: they call open_app() and then the App's queue, run_here(),
wait_for(), run_worker() or backup_database(). The App's repos lists the onboarded repositories and their tasks;
queue_repo_task() queues a run of one of them (the repo-task task), repo_progress() reads how far it got, and
repo_output_tail() and repo_output_text() read what its command printed. repo_runs(), last_repo_runs() and
last_task_runs() find a repository's latest runs, queued ones included. worker_count() says whether queued runs will
start, and an interface calls record_dead_runs() before it reads runs, so none that died shows as running.
create_schedule(), schedules(), get_schedule(), change_schedule() and delete_schedule() manage the schedules, whose runs
the worker queues; check_timing() reads when one runs, and schedule_of() finds the one that queued a run.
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
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from project_action_hub.bootstrap import (
    WEBHOOK_TIMEOUT_SECONDS,
    build_alert_delivery,
    build_repo_catalog,
    build_repo_run_store,
    build_repo_run_tools,
    build_schedule_store,
    build_webhook_sender,
)
from project_action_hub.core.clock import Clock
from project_action_hub.core.config import LoadedConfig, load_config
from project_action_hub.core.config.loader import CONFIG_DIR_VARIABLE, DEFAULT_ENVIRONMENT, ENVIRONMENT_VARIABLE
from project_action_hub.core.db import MigrationSource, database_path
from project_action_hub.core.exceptions import AppError, ConfigError, InvalidRequestError, OutputNotFoundError
from project_action_hub.core.logging import LogContext, configure_logging, configure_run_logging
from project_action_hub.core.tasking import (
    EXIT_BUSY,
    AlongWith,
    Dispatcher,
    Engine,
    RunRecord,
    RunStatus,
    SubprocessLauncher,
    TaskContext,
    TaskQueue,
    TaskRegistry,
    execute_run,
    open_engine,
    reconcile_orphans,
    scope_loader,
)
from project_action_hub.core.tasking.locks import CONSOLE_WORKER_PREFIX, WORKER_LOCK_WAIT_SECONDS, FileLock
from project_action_hub.ops import repo_tasks
from project_action_hub.ops import schedules as schedule_ops
from project_action_hub.ops.alerts import AlertTestResult, send_test
from project_action_hub.ops.repo_tasks import (
    REPO_TASK,
    OutputStream,
    RepoRunProgress,
    RepoTaskParams,
    is_repo_task,
    output_tail,
    output_text,
    run_repo_task,
)
from project_action_hub.ops.schedules import Day, Every, Schedule, ScheduleQueuer, SkipKind, Timing, timing_fields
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
    "Day",
    "Every",
    "OutputStream",
    "Repo",
    "RepoRunProgress",
    "RepoTask",
    "Schedule",
    "ScheduleState",
    "SkipKind",
    "TextTail",
    "Timing",
    "backup_database",
    "change_schedule",
    "check_timing",
    "child_command",
    "child_environment",
    "create_schedule",
    "current_time",
    "delete_schedule",
    "get_schedule",
    "is_repo_task",
    "last_repo_runs",
    "last_task_runs",
    "local_time",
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
    "schedule_of",
    "schedules",
    "send_test_alerts",
    "timing_fields",
    "wait_for",
    "worker_command",
    "worker_count",
]

REGISTRY = TaskRegistry()

# Schema changes of features that keep their own tables, applied after the core's when the engine opens:
#     MigrationSource("<feature>", files("project_action_hub.ops.<feature>") / "migrations")
MIGRATIONS: tuple[MigrationSource, ...] = (repo_tasks.MIGRATIONS, schedule_ops.MIGRATIONS)

RUN_CLAIMED_COMMAND = "run-claimed"
RUN_START_SECONDS = 30.0  # a claimed run's process may take this long to start before record_dead_runs() gives it up
SCHEDULE_SOURCE = "schedule:"  # the source of a run a schedule queued: this and the schedule's ID
SCHEDULE_STOP_SECONDS = 10.0  # a stopping worker gives the schedule it's queueing this long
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
    engine = open_engine(
        config,
        registry or REGISTRY,
        clock=clock,
        migrations=MIGRATIONS,
        load_scope=scope_loader(config, environ=environ, overrides=overrides),
    )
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
    along_with: AlongWith | None = None,
) -> RunRecord:
    """Queue a run of the onboarded repository `repo`'s task `task`. Raises RepoNotFoundError, UnknownTaskError or
    InvalidRequestError; nothing is stored then. Runs of the repository's exclusive tasks share a lock key, so a
    queued one takes no slot while another is running. The run may start tasks.max_attempts times, or as often as the
    task declares when that's more; whether a failure uses them is decided when it happens (ops.repo_tasks.runner).
    `along_with` changes other tables in the transaction that stores the run."""
    values = dict(inputs or {})
    spec = _check_repo_task(app, repo, task, values, dry_run=dry_run)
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
        along_with=along_with,
    )


def _check_repo_task(app: App, repo: str, task: str, values: Mapping[str, Any], *, dry_run: bool) -> RepoTask:
    """The repository's task, once the request fits it. Raises like queue_repo_task()."""
    entry = app.repos.get(repo)
    if entry.manifest is None:
        raise InvalidRequestError(f"{repo}'s manifest can't be used: {'; '.join(entry.problems)}")
    spec = entry.task(task)
    contract = app.repos.validator()
    problems = contract.input_problems(spec.inputs, values)
    if problems:
        raise InvalidRequestError(f"Invalid inputs for {repo} {task}: {'; '.join(problems)}")
    contract.build_argv(entry.manifest, task, values, dry_run=dry_run)
    return spec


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
    if not is_repo_task(run):
        raise OutputNotFoundError(f"Run {run.run_id} isn't a repository task run, so it has no output files")
    return app.config.paths.output_dir / run.run_id


# Schedules


@dataclass(frozen=True)
class ScheduleState:
    """A schedule, and why it can't queue a run as the repositories were last read; "" when it can."""

    schedule: Schedule
    problem: str

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready values, the same for the console and the API. `when` says the times in words."""
        return {
            **asdict(self.schedule),
            "timing": self.schedule.timing.model_dump(mode="json"),
            "when": self.schedule.timing.describe(),
            "enabled": self.schedule.enabled,
            "problem": self.problem,
        }


def check_timing(values: Mapping[str, Any]) -> Timing:
    """When a schedule runs: `every` (hourly, daily or weekly) with its `minute`, `at` or `days`. Raises
    InvalidRequestError naming what's wrong."""
    try:
        return Timing.model_validate(dict(values))
    except ValidationError as exc:
        messages = [(error["loc"], error["msg"].removeprefix("Value error, ")) for error in exc.errors()]
        problems = "; ".join(f"{'.'.join(map(str, where))}: {what}" if where else what for where, what in messages)
        raise InvalidRequestError(f"Invalid times: {problems}") from exc


def create_schedule(  # noqa: PLR0913 - one keyword per schedule option
    app: App,
    repo: str,
    task: str,
    inputs: Mapping[str, Any] | None = None,
    *,
    timing: Timing,
    ctx: LogContext,
    dry_run: bool = False,
    enabled: bool = True,
) -> ScheduleState:
    """Have the worker queue runs of the repository `repo`'s task `task` at the times of `timing`, the first one after
    now. The request is checked, and refused, as queue_repo_task() does."""
    values = dict(inputs or {})
    _check_repo_task(app, repo, task, values, dry_run=dry_run)
    schedule = build_schedule_store(app.config, clock=app.engine.clock).create(
        repo=repo, task=task, inputs=values, dry_run=dry_run, timing=timing, enabled=enabled
    )
    ctx.info(f"Created schedule {schedule.schedule_id}: {repo} {task}, {timing.describe()}", "schedule.created")
    return ScheduleState(schedule, "")


def schedules(app: App) -> list[ScheduleState]:
    """Every schedule, by repository and task."""
    return [_state(app, schedule) for schedule in build_schedule_store(app.config, clock=app.engine.clock).all()]


def get_schedule(app: App, schedule_id: int) -> ScheduleState:
    """Raises ScheduleNotFoundError."""
    return _state(app, build_schedule_store(app.config, clock=app.engine.clock).get(schedule_id))


def change_schedule(  # noqa: PLR0913 - one keyword per schedule option
    app: App,
    schedule_id: int,
    *,
    ctx: LogContext,
    inputs: Mapping[str, Any] | None = None,
    dry_run: bool | None = None,
    timing: Timing | None = None,
    enabled: bool | None = None,
) -> ScheduleState:
    """Change what's given; `enabled` pauses or resumes it. Its next run is then the first one due after now, so no
    change ever starts a run at once. New inputs or a new dry-run setting are checked as queue_repo_task() does; one
    that can't run any more can still be paused, resumed or given other times. Raises ScheduleNotFoundError too."""
    store = build_schedule_store(app.config, clock=app.engine.clock)
    if inputs is not None or dry_run is not None:
        old = store.get(schedule_id)
        _check_repo_task(
            app,
            old.repo,
            old.task,
            old.inputs if inputs is None else inputs,
            dry_run=old.dry_run if dry_run is None else dry_run,
        )
    schedule = store.update(schedule_id, inputs=inputs, dry_run=dry_run, timing=timing, enabled=enabled)
    state = "on" if schedule.enabled else "paused"
    ctx.info(f"Changed schedule {schedule_id}: {schedule.timing.describe()}, {state}", "schedule.changed")
    return _state(app, schedule)


def delete_schedule(app: App, schedule_id: int, *, ctx: LogContext) -> Schedule:
    """Delete the schedule; its runs stay. Raises ScheduleNotFoundError."""
    schedule = build_schedule_store(app.config, clock=app.engine.clock).delete(schedule_id)
    ctx.info(f"Deleted schedule {schedule_id}: {schedule.repo} {schedule.task}", "schedule.deleted")
    return schedule


def schedule_of(run: RunRecord) -> int | None:
    """The ID of the schedule that queued the run, which may be deleted by now; None when something else did."""
    number = run.source.removeprefix(SCHEDULE_SOURCE)
    return int(number) if number != run.source and number.isdecimal() else None


def current_time(app: App) -> datetime:
    """Now, in this machine's local time, as schedules use it."""
    clock = app.engine.clock
    return clock.local(clock.now())


def local_time(app: App, moment: str) -> datetime:
    """A stored time in this machine's local time, as schedules use it."""
    return app.engine.clock.local(datetime.fromisoformat(moment))


def _state(app: App, schedule: Schedule) -> ScheduleState:
    try:
        _check_repo_task(app, schedule.repo, schedule.task, schedule.inputs, dry_run=schedule.dry_run)
    except AppError as exc:
        return ScheduleState(schedule, str(exc))
    return ScheduleState(schedule, "")


def build_schedule_queuer(app: App, ctx: LogContext) -> ScheduleQueuer:
    """What the worker queues the due schedules' runs with. It reads the repositories again first, in a catalog of its
    own, so a manifest changed since the worker started counts."""
    own = replace(app, repos=build_repo_catalog(app.config, clock=app.engine.clock))

    def queue(schedule: Schedule, log: LogContext, along_with: AlongWith) -> RunRecord:
        return queue_repo_task(
            own,
            schedule.repo,
            schedule.task,
            schedule.inputs,
            ctx=log,
            dry_run=schedule.dry_run,
            source=f"{SCHEDULE_SOURCE}{schedule.schedule_id}",
            along_with=along_with,
        )

    return ScheduleQueuer(
        store=build_schedule_store(app.config, clock=app.engine.clock), refresh=own.repos.reload, queue=queue, log=ctx
    )


# Workers and runs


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
    """Queue the runs of due schedules, start queued runs, each in its own process, and send the alerts of runs that
    ended, until `stop` is set. Runs still going then keep running and record their own result."""
    launcher = SubprocessLauncher(list(command or child_command()), env=child_environment(app.config))
    alerts = build_alert_delivery(app.config, log=ctx, clock=app.engine.clock)
    due = build_schedule_queuer(app, ctx)
    try:
        Dispatcher(engine=app.engine, launcher=launcher, log=ctx, on_tick=(due.tick, alerts.tick)).run_forever(stop)
    finally:
        due.stop(SCHEDULE_STOP_SECONDS)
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
    engine = open_engine(
        config, registry or REGISTRY, migrations=MIGRATIONS, load_scope=scope_loader(config, environ=environ)
    )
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
