"""Runs of the onboarded repositories' tasks: queueing one, how far it got, the latest ones, and what they printed."""

from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from project_action_hub.bootstrap import build_repo_run_store
from project_action_hub.core.exceptions import InvalidRequestError, OutputNotFoundError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import AlongWith, RunRecord, RunStatus
from project_action_hub.ops.repo_tasks import (
    REPO_TASK,
    OutputStream,
    RepoRunProgress,
    is_repo_task,
    output_tail,
    output_text,
)
from project_action_hub.services.files import TextTail
from project_action_hub.services.repos import RepoTask
from project_action_hub.tasks.app import App

OUTPUT_TAIL_LINES, OUTPUT_TAIL_BYTES = 200, 64 * 1024  # how much of an output file repo_output_tail() reads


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
    spec = check_repo_task(app, repo, task, values, dry_run=dry_run)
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


def check_repo_task(app: App, repo: str, task: str, values: Mapping[str, Any], *, dry_run: bool) -> RepoTask:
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
