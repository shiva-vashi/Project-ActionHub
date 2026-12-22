"""Running one task of an onboarded repository through its command line, as the task contract defines.

run_repo_task() runs inside a run's own process. It builds the command line from the manifest copy the catalog saved,
starts it in the repository (never through a shell) with ACTIONHUB_RUN_ID and ACTIONHUB_EVENTS_FILE set, records the
progress events as they arrive, and maps the exit code through the manifest's invoke.exit_codes to the run's end:

    succeeded                       the run succeeds; its result says what ran and how far it got
    cancelled                       the run is cancelled
    busy                            retried while attempts are left: the app's own run lock was taken, so it did no
                                    work
    failed, crashed                 the run fails with error code repo_<outcome>; retried only when the task is safe to
                                    run again
    invalid_input                   the run fails with error code repo_invalid_input

A command that has run and then timed out, failed or crashed may have done half its work, such as an upload. So the run
starts again by itself only when the task's manifest declares it safe (retry.safe), up to its retry.max_attempts. The
manifest copy decides, both when an attempt fails and when the next one starts: that also covers a run queued, or put
back in the queue, by an older ActionHub.

An exclusive task first takes the repository's run lock, so two exclusive tasks of one repository never run together.
The queue already keeps them apart with the run's lock key; the lock is the backstop, e.g. for a run queued without one.
The run's timeout (the task's timeout_seconds, else tasks.timeout_seconds) and a cancel kill the command and every
process it started. The timeout counts from the command's start; a wait for the run lock before it has the same limit of
its own. The command's process ID is kept in the run's pids file while it runs, so the worker can kill it too if it has
to kill this process.

Once the attempt has started, recording its progress is best effort: a database or file failure there is logged as a
warning, and never stops the command or changes how the run ends.
"""

import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from project_action_hub.core.config.loader import (
    CONFIG_DIR_VARIABLE,
    ENVIRONMENT_VARIABLE,
    OVERRIDE_PREFIX,
    SECRETS_FILE_VARIABLE,
)
from project_action_hub.core.exceptions import AppError, InvalidRequestError, TaskCancelledError
from project_action_hub.core.logging import CLASSIFIER, ErrorCode, LogContext
from project_action_hub.core.logging.errors import Classification, classify_error
from project_action_hub.core.tasking import TaskContext
from project_action_hub.core.tasking.locks import FileLock
from project_action_hub.ops.repo_tasks.events import EventEntry, EventReader
from project_action_hub.ops.repo_tasks.store import RepoRunProgress, RepoRunStore
from project_action_hub.services.commands import Command, CommandResult, Watch, is_path_variable
from project_action_hub.services.files import read_tail
from project_action_hub.services.repos import ContractValidator, ManifestSnapshot, RetryRule, safe_file_name

RUN_ID_VARIABLE = "ACTIONHUB_RUN_ID"
EVENTS_FILE_VARIABLE = "ACTIONHUB_EVENTS_FILE"
EVENTS_FILE, STDOUT_FILE, STDERR_FILE = "events.jsonl", "stdout.txt", "stderr.txt"
OUTPUT_LIMIT = 64 * 1024  # characters of a prints_only task's output kept in the result
STDERR_TAIL = 500  # characters of standard error quoted in a failed run's error
STDERR_READ_BYTES = 64 * 1024  # how much of its end is read for that
LOCK_POLL_SECONDS = 0.5
CANCELLED, TIMEOUT = "cancelled", "timeout"
SUCCEEDED, BUSY, FAILED, CRASHED = "succeeded", "busy", "failed", "crashed"
MAYBE_HALF_DONE = frozenset({FAILED, CRASHED})  # outcomes retried only for a task that's safe to run again
# ActionHub's own settings: a repository made from the same template would read them as its own.
HUB_VARIABLES = frozenset({CONFIG_DIR_VARIABLE, ENVIRONMENT_VARIABLE, SECRETS_FILE_VARIABLE})
# Set by `uv run` and by a virtual environment's activate script. uv uses UV_PROJECT_ENVIRONMENT as the project's
# environment, so it's dropped only when it names ActionHub's.
VENV_VARIABLE = "VIRTUAL_ENV"
VENV_VARIABLES = frozenset({VENV_VARIABLE, "VIRTUAL_ENV_PROMPT"})
UV_VENV_VARIABLE = "UV_PROJECT_ENVIRONMENT"
VENV_SCRIPTS = "Scripts" if os.name == "nt" else "bin"
OWN_VENV = sys.prefix if sys.prefix != sys.base_prefix else None  # the virtual environment ActionHub runs in
OUTPUT_ENCODING_VARIABLE = "PYTHONIOENCODING"


class RepoTaskParams(BaseModel):
    """The inputs of the repo-task task: which repository task to run, and its own inputs."""

    model_config = ConfigDict(extra="forbid")

    repo: str = Field(min_length=1)
    task: str = Field(min_length=1)
    inputs: dict[str, Any] = Field(default_factory=dict)


class RepoRunError(AppError):
    """A repository task run that ended badly, with a stable error code and whether a retry may help."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def classify(exc: BaseException) -> Classification | None:
    return (exc.code, exc.retryable) if isinstance(exc, RepoRunError) else None


CLASSIFIER.register(classify)


class CommandRunner(Protocol):
    def run(self, command: Command, watch: Watch) -> CommandResult:
        """Run `command` to its end, or until `watch` returns a reason to stop it."""


@dataclass(frozen=True)
class RepoRunTools:
    """What a run needs besides its context: the manifest copy, the contract, how to run a program, and where
    progress and locks go."""

    snapshot: ManifestSnapshot
    contract: ContractValidator
    runner: CommandRunner
    store: RepoRunStore
    locks_dir: Path  # the repositories' run locks: <locks_dir>/<repo>.lock
    timeout_seconds: float  # for a task that declares none; 0: no limit
    environ: Mapping[str, str]
    monotonic: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class RunRules:
    """How long the command may run, who set that limit, and whether it may run again after a failure."""

    timeout_seconds: float  # 0: no limit
    timeout_source: str
    retry: RetryRule

    @classmethod
    def of(cls, task: Mapping[str, Any], repo: str, default_timeout: float) -> RunRules:
        """The rules of a manifest's task: its own timeout, or else ActionHub's."""
        own = task.get("timeout_seconds")
        return cls(
            timeout_seconds=default_timeout if own is None else own,
            timeout_source="tasks.timeout_seconds in ActionHub's config"
            if own is None
            else f"timeout_seconds in {repo}'s manifest",
            retry=RetryRule.of(task),
        )

    @property
    def timeout(self) -> str:
        """The limit in an error's words."""
        return f"{self.timeout_seconds:g} s timeout ({self.timeout_source})"

    def deadline(self, now: float) -> float | None:
        return now + self.timeout_seconds if self.timeout_seconds else None


class BestEffort:
    """Lets a run go on when work it doesn't depend on hits a database or file failure. The failure is logged as a
    warning once, then not again until the same work has succeeded; any other exception passes through."""

    def __init__(self, log: LogContext) -> None:
        self._log = log
        self._failing: set[str] = set()

    @contextmanager
    def __call__(self, what: str) -> Iterator[None]:
        try:
            yield
        except (sqlite3.Error, OSError) as exc:
            if what not in self._failing:
                self._failing.add(what)
                self._log.warning(f"Couldn't {what}: {type(exc).__name__}: {exc}", "repo_run.progress")
        else:
            self._failing.discard(what)


def run_repo_task(ctx: TaskContext, params: RepoTaskParams, tools: RepoRunTools) -> dict[str, Any]:
    """Run the repository task. Returns the run's result; raises RepoRunError, TaskCancelledError, or TimeoutError when
    it waited too long for the run lock."""
    manifest = tools.snapshot.manifest
    task = _task(manifest, params)
    rules = RunRules.of(task, params.repo, tools.timeout_seconds)
    _refuse_unsafe_rerun(ctx, tools, rules.retry)
    problems = tools.contract.input_problems(task["inputs"], params.inputs)
    if problems:
        raise RepoRunError("repo_invalid_input", f"Invalid inputs for {params.task}: {'; '.join(problems)}")
    try:
        argv = tools.contract.build_argv(manifest, params.task, params.inputs, dry_run=ctx.dry_run)
    except InvalidRequestError as exc:
        raise RepoRunError("repo_invalid_input", str(exc)) from exc
    invoke = manifest["invoke"]
    cwd = _working_folder(tools.snapshot.path, invoke.get("cwd", "."))
    events = ctx.output_dir / EVENTS_FILE
    events.unlink(missing_ok=True)
    run_id = ctx.run.run_id
    tools.store.start(run_id, attempt=ctx.run.attempt, repo=params.repo, task=params.task, argv=argv)
    command = Command(
        argv=argv,
        cwd=cwd,
        env=repo_environment(tools.environ, run_id=run_id, events_file=events),
        stdout=ctx.output_dir / STDOUT_FILE,
        stderr=ctx.output_dir / STDERR_FILE,
        pid_file=ctx.pids_file,
    )
    lock = FileLock(tools.locks_dir / f"{safe_file_name(params.repo)}.lock")
    with ctx.step("run"):
        try:
            if task.get("exclusive"):
                _take_run_lock(ctx, tools, lock, rules, params.repo)
            exit_code = _run(ctx, tools, command, events, rules)
        finally:
            lock.release()
    outcome = outcome_of(invoke, exit_code)
    _finish(ctx, tools, exit_code, outcome)
    progress: RepoRunProgress | None = None
    with BestEffort(ctx.log)("read the run's progress"):
        progress = tools.store.get(run_id, log_limit=0)
    if outcome == SUCCEEDED:
        return _result(params, task, command, exit_code, progress)
    raise _failure(ctx, params, command, exit_code, outcome, rules)


def _refuse_unsafe_rerun(ctx: TaskContext, tools: RepoRunTools, retry: RetryRule) -> None:
    """Fail the run, keeping its last error, when an earlier attempt's command ran and failed and the task isn't safe
    to run again. An older ActionHub queued such attempts, and so did this one if the task was declared safe then."""
    if ctx.run.attempt == 1 or retry.allows(ctx.run.attempt):
        return
    last = tools.store.get(ctx.run.run_id, log_limit=0)
    if last is not None and last.outcome in MAYBE_HALF_DONE:
        raise RepoRunError(
            ctx.run.error_code or f"repo_{last.outcome}",
            f"{ctx.run.error_message or 'The last attempt failed'}. Not run again: the task's manifest doesn't allow it"
            " (retry)",
        )


def _finish(ctx: TaskContext, tools: RepoRunTools, exit_code: int, outcome: str) -> None:
    with BestEffort(ctx.log)("record how the command ended"):
        tools.store.finish(ctx.run.run_id, exit_code=exit_code, outcome=outcome)


def _task(manifest: Mapping[str, Any], params: RepoTaskParams) -> Mapping[str, Any]:
    for task in manifest["tasks"]:
        if task["name"] == params.task:
            found: Mapping[str, Any] = task
            return found
    raise RepoRunError("repo_invalid_input", f"{params.repo} has no task {params.task!r}")


def _working_folder(root: Path, cwd: str) -> Path:
    folder = (root / cwd).resolve()
    if not folder.is_relative_to(root.resolve()):
        raise RepoRunError("repo_invalid_input", f"invoke.cwd {cwd!r} is outside the repository")
    if not folder.is_dir():
        raise RepoRunError("repo_not_found", f"The folder {folder} doesn't exist")
    return folder


def repo_environment(
    environ: Mapping[str, str], *, run_id: str, events_file: Path, own_venv: str | None = OWN_VENV
) -> dict[str, str]:
    """The command's environment: ActionHub's own, without its settings and its virtual environment, plus the run's
    ID and events file. Python commands write their output in UTF-8, unless the environment already chooses."""
    active_venv = next((value for name, value in environ.items() if name.upper() == VENV_VARIABLE), None)
    venvs = [venv for venv in (own_venv, active_venv) if venv]
    env = {}
    for name, value in environ.items():
        key = name.upper()
        if key in HUB_VARIABLES or key.startswith(OVERRIDE_PREFIX) or key in VENV_VARIABLES:
            continue
        if key == UV_VENV_VARIABLE and _folder_key(value) in {_folder_key(venv) for venv in venvs}:
            continue
        env[name] = _without_scripts(value, venvs) if is_path_variable(name) else value
    if OUTPUT_ENCODING_VARIABLE not in {name.upper() for name in env}:
        env[OUTPUT_ENCODING_VARIABLE] = "utf-8"  # stdout.txt and stderr.txt are read as UTF-8
    env[RUN_ID_VARIABLE] = run_id
    env[EVENTS_FILE_VARIABLE] = str(events_file)
    return env


def _without_scripts(path: str, venvs: list[str]) -> str:
    """The PATH value `path` without the virtual environments' scripts folders; the other entries stay as they are."""
    scripts = {_folder_key(os.path.join(venv.strip('"'), VENV_SCRIPTS)) for venv in venvs}  # noqa: PTH118 - str paths
    return os.pathsep.join(entry for entry in path.split(os.pathsep) if _folder_key(entry) not in scripts)


def _folder_key(folder: str) -> str:
    """`folder` in the form paths are compared in: no quotes or trailing separator, and any case on Windows."""
    return os.path.normcase(os.path.normpath(folder.strip('"')))


def _take_run_lock(ctx: TaskContext, tools: RepoRunTools, lock: FileLock, rules: RunRules, repo: str) -> None:
    """Wait for the repository's run lock, checking for a cancel meanwhile, for as long as the command may run. The
    command hasn't started, so a wait that takes too long is retried whatever the task declares."""
    if lock.try_acquire():
        return
    deadline = rules.deadline(tools.monotonic())
    waiting = False
    best_effort = BestEffort(ctx.log)
    while not lock.try_acquire():
        if not waiting:
            message = f"Waiting for {repo}'s run lock: another exclusive task is running"
            with best_effort("record the wait for the run lock"):
                tools.store.log(ctx.run.run_id, "info", message)
                waiting = True
        ctx.check_cancelled()
        if deadline is not None and tools.monotonic() >= deadline:
            raise TimeoutError(f"Still waiting for {repo}'s run lock after the {rules.timeout}")
        time.sleep(LOCK_POLL_SECONDS)


def _run(ctx: TaskContext, tools: RepoRunTools, command: Command, events: Path, rules: RunRules) -> int:
    """Run the command to its end, recording its events. Raises TaskCancelledError, or RepoRunError with code
    "timeout", when it was stopped."""
    run_id = ctx.run.run_id
    reader = EventReader(events, run_id, tools.contract.event_problems)

    best_effort = BestEffort(ctx.log)
    pending: list[EventEntry] = []  # read but not stored yet: the reader never returns an entry twice

    def record(*, final: bool = False) -> None:
        with best_effort("read the events file"):
            pending.extend(reader.read(final=final).entries)
        with best_effort("record the run's progress"):
            tools.store.apply(run_id, pending)
            pending.clear()
        if final and pending:
            ctx.log.warning(f"{len(pending)} progress entries were not recorded", "repo_run.progress")

    def watch() -> str | None:
        record()
        cancelled = False
        with best_effort("check for a cancel request"):
            cancelled = ctx.is_cancel_requested()
        if cancelled:
            return CANCELLED
        if deadline is not None and tools.monotonic() >= deadline:
            return TIMEOUT
        return None

    may_rerun = rules.retry.allows(ctx.run.attempt + 1)
    deadline = rules.deadline(tools.monotonic())
    try:
        result = tools.runner.run(command, watch)
    except FileNotFoundError as exc:
        raise RepoRunError("repo_not_found", f"Couldn't start {command.argv[0]}: {exc}") from exc
    except (TimeoutError, ConnectionError) as exc:  # retryable by themselves, but the command may have run
        raise RepoRunError(classify_error(exc)[0], str(exc), retryable=may_rerun) from exc
    finally:
        record(final=True)
    if result.stopped == CANCELLED:
        _finish(ctx, tools, result.exit_code, CANCELLED)
        raise TaskCancelledError(f"Run {run_id} was cancelled; its command was stopped")
    if result.stopped == TIMEOUT:
        _finish(ctx, tools, result.exit_code, FAILED)
        raise RepoRunError(ErrorCode.TIMEOUT, f"Stopped after the {rules.timeout}", retryable=may_rerun)
    return result.exit_code


def outcome_of(invoke: Mapping[str, Any], exit_code: int) -> str:
    """What the exit code means, by invoke.exit_codes: a code not listed means failed. Without exit_codes, 0 means
    succeeded."""
    codes: Mapping[str, str] = invoke.get("exit_codes") or {"0": SUCCEEDED}
    return codes.get(str(exit_code), FAILED)


def _result(
    params: RepoTaskParams,
    task: Mapping[str, Any],
    command: Command,
    exit_code: int,
    progress: RepoRunProgress | None,
) -> dict[str, Any]:
    """The result of a run that succeeded."""
    result: dict[str, Any] = {
        "repo": params.repo,
        "task": params.task,
        "exit_code": exit_code,
        "outcome": SUCCEEDED,
        "done": progress.done if progress else None,
        "total": progress.total if progress else None,
    }
    if task.get("prints_only"):
        result["output"] = _read_text(command.stdout)[:OUTPUT_LIMIT]
    return result


def _failure(  # noqa: PLR0913, PLR0917 - everything the run's end is decided from
    ctx: TaskContext, params: RepoTaskParams, command: Command, exit_code: int, outcome: str, rules: RunRules
) -> TaskCancelledError | RepoRunError:
    """What the outcome of a run that didn't succeed means, as the exception to raise."""
    what = f"{params.repo} {params.task}"
    if outcome == CANCELLED:
        return TaskCancelledError(f"{what} exited with code {exit_code}: cancelled")
    message = f"{what} exited with code {exit_code} ({outcome})"
    stderr = _stderr_excerpt(command.stderr)
    if stderr:
        message += f": {stderr}"
    retryable = outcome == BUSY or (outcome in MAYBE_HALF_DONE and rules.retry.allows(ctx.run.attempt + 1))
    return RepoRunError(f"repo_{outcome}", message, retryable=retryable)


def _stderr_excerpt(path: Path) -> str:
    """The last STDERR_TAIL characters of standard error, from the first line that starts in them if one does."""
    try:
        text = read_tail(path, max_lines=STDERR_READ_BYTES, max_bytes=STDERR_READ_BYTES).text.strip()
    except FileNotFoundError:
        return ""
    if len(text) <= STDERR_TAIL:
        return text
    _, _, lines = text[-STDERR_TAIL - 1 :].partition("\n")  # one more: a line may start exactly at the limit
    return lines.lstrip() or text[-STDERR_TAIL:]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""
