"""The runs' pages: running, queued and recent runs, a run with its progress and output, and the forms that queue a task
by name, cancel a run and change its priority."""

import json
from collections.abc import Collection
from typing import Annotated

from fastapi import FastAPI, Form, Query, Request
from fastapi.params import Depends as Dependency
from fastapi.responses import HTMLResponse, Response, StreamingResponse

from project_action_hub import tasks
from project_action_hub.core.exceptions import InvalidRequestError, OutputNotFoundError, ScheduleNotFoundError
from project_action_hub.core.tasking import RunRecord, RunStatus
from project_action_hub.interfaces.http import plain_text, request_log
from project_action_hub.interfaces.web.forms import read_priority
from project_action_hub.interfaces.web.pages import Pages, find_task
from project_action_hub.interfaces.web.run_info import SOURCE, run_redirect, run_repo

RECENT = 25
FINISHED = (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED)
PROGRESS_LOG_LINES = 200  # a run's latest log lines its page shows


def add_run_routes(web: FastAPI, pages: Pages, same_origin: Dependency) -> None:
    """The runs' pages, and the forms that queue, cancel and reorder them."""
    app, page = pages.app, pages.page

    @web.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request, repo: str = "", chosen: Annotated[str, Query(alias="status")] = "") -> HTMLResponse:
        only = read_status(chosen)
        tasks.record_dead_runs(app, request_log(request))
        return page(
            request,
            "runs.html",
            groups=run_groups(app, repo, only),
            repo=repo,
            status=chosen,
            statuses=[s.value for s in RunStatus],
            tasks=app.queue.tasks(),
        )

    @web.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str) -> HTMLResponse:
        tasks.record_dead_runs(app, request_log(request))
        record = app.queue.get(run_id)
        return page(
            request,
            "run.html",
            run=record,
            steps=app.queue.steps(run_id),
            params=json.dumps(record.params, indent=2),
            result=None if record.result is None else json.dumps(record.result, indent=2),
            progress=tasks.repo_progress(app, run_id, log_limit=PROGRESS_LOG_LINES),
            output=output_tails(app, record),
            can_repeat=can_repeat(app, record),
            schedule_id=stored_schedule(app, record),
        )

    @web.get("/runs/{run_id}/progress", response_class=HTMLResponse)
    def progress_panel(request: Request, run_id: str) -> HTMLResponse:
        tasks.record_dead_runs(app, request_log(request))
        record = app.queue.get(run_id)
        progress = tasks.repo_progress(app, run_id, log_limit=PROGRESS_LOG_LINES)
        values = {"run": record, "progress": progress, "output": output_tails(app, record), **pages.workers()}
        return pages.templates.TemplateResponse(request, "_poll.html", values)

    @web.get("/runs/{run_id}/output/{stream}", response_class=StreamingResponse)
    def output_file(run_id: str, stream: tasks.OutputStream) -> StreamingResponse:
        return plain_text(tasks.repo_output_text(app, app.queue.get(run_id), stream))

    @web.post("/runs", dependencies=[same_origin])
    def submit(  # noqa: PLR0913, PLR0917 - FastAPI passes one parameter per form field
        request: Request,
        task: Annotated[str, Form()],
        params: Annotated[str, Form()] = "{}",
        scope: Annotated[str, Form()] = "",
        priority: Annotated[str, Form()] = "",
        dry_run: Annotated[bool, Form()] = False,
    ) -> Response:
        try:
            values = json.loads(params or "{}")
        except json.JSONDecodeError as exc:
            raise InvalidRequestError(f"Inputs aren't JSON: {exc}") from exc
        if not isinstance(values, dict):
            raise InvalidRequestError("Inputs must be a JSON object")
        record = app.queue.submit(
            task,
            values,
            ctx=request_log(request),
            scope=scope.strip() or None,
            priority=read_priority(priority),
            dry_run=dry_run,
            source=SOURCE,
        )
        return run_redirect(record.run_id)

    @web.post("/runs/{run_id}/cancel", dependencies=[same_origin])
    def cancel(request: Request, run_id: str) -> Response:
        record = app.queue.cancel(run_id, ctx=request_log(request))
        return run_redirect(record.run_id)

    @web.post("/runs/{run_id}/priority", dependencies=[same_origin])
    def set_priority(request: Request, run_id: str, priority: Annotated[int, Form()]) -> Response:
        record = app.queue.set_priority(run_id, priority, ctx=request_log(request))
        return run_redirect(record.run_id)


def read_status(text: str) -> RunStatus | None:
    """The status to show runs of; None for any."""
    if not text:
        return None
    try:
        return RunStatus(text)
    except ValueError as exc:
        raise InvalidRequestError(f"No run status {text!r}; use {', '.join(RunStatus)}") from exc


def run_groups(app: tasks.App, repo: str, only: RunStatus | None) -> list[tuple[str, list[RunRecord]]]:
    """The Runs page's tables, (heading, runs): running, queued and recent runs. With `repo`, that repository's runs;
    with `only`, just the table of that status."""

    def of_repo(runs: list[RunRecord]) -> list[RunRecord]:
        return [run for run in runs if not repo or (run_repo(run) or ("", ""))[0] == repo]

    groups: list[tuple[str, list[RunRecord]]] = []
    if only in (None, RunStatus.RUNNING):
        groups.append(("Running", of_repo(app.queue.running())))
    if only in (None, RunStatus.QUEUED):
        groups.append(("Queued", of_repo(app.queue.queued())))
    if only is None or only in FINISHED:
        groups.append(("Recent", recent_runs(app, repo, FINISHED if only is None else (only,))))
    return groups


def recent_runs(app: tasks.App, repo: str, statuses: Collection[RunStatus]) -> list[RunRecord]:
    """The latest finished runs with one of `statuses`, of the repository `repo` or, when it's empty, of any task."""
    if repo:
        return tasks.repo_runs(app, repo, statuses=statuses, limit=RECENT)
    return app.queue.history(statuses=statuses, limit=RECENT)


def can_repeat(app: tasks.App, run: RunRecord) -> bool:
    """Whether the run is a repository task's, and that repository still has the task."""
    repo = run_repo(run)
    return repo is not None and find_task(app, *repo) is not None


def stored_schedule(app: tasks.App, run: RunRecord) -> int | None:
    """The ID of the schedule that queued the run, None when nothing or a deleted schedule did."""
    schedule_id = tasks.schedule_of(run)
    try:
        return None if schedule_id is None else tasks.get_schedule(app, schedule_id).schedule.schedule_id
    except ScheduleNotFoundError:
        return None


def output_tails(app: tasks.App, run: RunRecord) -> list[tuple[str, tasks.TextTail | None]]:
    """Each output stream's name and tail, None when it has no file. Empty for a run that isn't a repository's."""
    if run_repo(run) is None:
        return []
    tails: list[tuple[str, tasks.TextTail | None]] = []
    for stream in tasks.OutputStream:
        try:
            tails.append((stream.value, tasks.repo_output_tail(app, run, stream)))
        except OutputNotFoundError:
            tails.append((stream.value, None))
    return tails
