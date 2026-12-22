"""The web UI: the onboarded repositories, a form per repository task, the queue and recent runs, and a page per
run with its steps, a repository task's live progress and output, a cancel button and a priority form.

    /                                the repositories, one card each; POST /repos/reload reads the catalog again
    /repos/<repo>                    a repository's tasks, by category
    /repos/<repo>/tasks/<task>       a task's form, made from its inputs schema, and its latest runs; POST queues a
                                     run. ?from=<run_id> fills the form in from that run of the task
    /runs                            running, queued and recent runs; ?repo= and ?status= filter them. When the app
                                     has tasks callers can queue by name, also a form for those
    /runs/<run_id>                   one run; /runs/<run_id>/progress is its progress and output, which the page polls
    /repos/<repo>/tasks/<task>/schedule  the same form with times, to schedule the task; POST creates the schedule
    /schedules                       every schedule: its next run, last run and any problem
    /schedules/<id>                  one schedule and its form; POST changes it, and POST to /schedules/<id>/pause,
                                     /resume and /delete does that
    /runs/<run_id>/output/<stream>   all of a repository task's stdout or stderr, as plain text

The pages that show runs first record any whose worker and process are both gone as abandoned: a GET writes at most
that, once per run.

Forms post back to the same origin only: a POST whose Origin (or Referer) isn't one of server.allowed_hosts is
refused, so another site can't make the browser queue or cancel runs, or change schedules.
"""

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, status
from fastapi.params import Depends as Dependency
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from project_action_hub import __version__, tasks
from project_action_hub.core.clock import to_iso
from project_action_hub.core.exceptions import (
    AppError,
    InvalidRunStateError,
    OutputNotFoundError,
    RepoCatalogError,
    RepoNotFoundError,
    RunNotFoundError,
    ScheduleNotFoundError,
    UnknownTaskError,
)
from project_action_hub.core.tasking import InvalidRequestError, RunRecord, RunStatus
from project_action_hub.interfaces.http import add_common_middleware, plain_text, request_log
from project_action_hub.interfaces.web.forms import Prefill, fields_for, parse_inputs, posted_inputs, prefill

SOURCE = "web"
TEMPLATES = Path(__file__).parent / "templates"
STATIC = Path(__file__).parent / "static"
RECENT = 25
TASK_RECENT = 5  # a task's latest runs its form page lists
FINISHED = (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED)
MAX_PRIORITY = 2**63 - 1  # what the database's integer holds
PROGRESS_LOG_LINES = 200  # a run's latest log lines its page shows
OTHER = "Other"  # the group of tasks without a category
ERROR_STATUS: dict[type[AppError], int] = {
    UnknownTaskError: status.HTTP_404_NOT_FOUND,
    RunNotFoundError: status.HTTP_404_NOT_FOUND,
    RepoNotFoundError: status.HTTP_404_NOT_FOUND,
    OutputNotFoundError: status.HTTP_404_NOT_FOUND,
    ScheduleNotFoundError: status.HTTP_404_NOT_FOUND,
    InvalidRunStateError: status.HTTP_409_CONFLICT,
    InvalidRequestError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    RepoCatalogError: status.HTTP_503_SERVICE_UNAVAILABLE,
}


SECTIONS = {
    "runs.html": "runs",
    "run.html": "runs",
    "schedules.html": "schedules",
    "schedule.html": "schedules",
}


@dataclass(frozen=True)
class ScheduleForm:
    """What a schedule's form shows, as entered."""

    values: dict[str, str] = field(default_factory=dict)  # the inputs
    dry_run: bool = False
    every: str = "daily"
    minute: str = "0"
    at: str = "06:00"
    days: tuple[str, ...] = ()

    @classmethod
    def posted(cls, form: Mapping[str, str], days: Sequence[str]) -> ScheduleForm:
        return cls(
            values=posted_inputs(form),
            dry_run=form.get("dry_run") == "true",
            every=form.get("every", ""),
            minute=form.get("minute", ""),
            at=form.get("at", ""),
            days=tuple(days),
        )

    def timing(self) -> tasks.Timing:
        """The times, from the fields that belong to `every`: the form posts the others too. Raises
        InvalidRequestError."""
        entered = {"minute": self.minute.strip() or None, "at": self.at.strip() or None, "days": self.days}
        wanted = {"hourly": ("minute",), "daily": ("at",), "weekly": ("at", "days")}.get(self.every, ())
        return tasks.check_timing({"every": self.every, **{name: entered[name] for name in wanted}})


@dataclass(frozen=True)
class Pages:
    """Renders the UI's pages: every one gets the app's name, the request's tracking ID and the sidebar, which
    shows whether a worker is running."""

    app: tasks.App
    templates: Jinja2Templates

    def page(self, request: Request, name: str, code: int = status.HTTP_200_OK, **values: Any) -> HTMLResponse:
        try:
            sidebar, catalog_error = self.app.repos.repos(), ""
        except RepoCatalogError as exc:  # every page still renders; the sidebar says why it has no repositories
            sidebar, catalog_error = (), str(exc)
        context = {
            "app_name": self.app.config.settings.app.name,
            "environment": self.app.config.environment.value,
            "tracking_id": request_log(request).tracking_id,
            "sidebar_repos": sidebar,
            "catalog_error": catalog_error,
            **self.workers(),
            "section": SECTIONS.get(name, "repos"),
            **values,
        }
        return self.templates.TemplateResponse(request, name, context, status_code=code)

    def workers(self) -> dict[str, Any]:
        """What _worker.html and _no_worker.html show."""
        return {"workers": tasks.worker_count(self.app), "worker_command": tasks.worker_command(self.app)}

    def task_form(  # noqa: PLR0913 - everything the form shows
        self,
        request: Request,
        repo: tasks.Repo,
        task: tasks.RepoTask,
        *,
        values: dict[str, str] | None = None,
        dry_run: bool = False,
        priority: str = "",
        error: str = "",
        repeated: RunRecord | None = None,
        notes: Sequence[str] = (),
        code: int = status.HTTP_200_OK,
    ) -> HTMLResponse:
        """The task's form. `repeated` is the run it's filled in from; `notes` say what couldn't be filled in."""
        tasks.record_dead_runs(self.app, request_log(request))
        return self.page(
            request,
            "task.html",
            code,
            repo=repo,
            task=task,
            fields=fields_for(task.inputs),
            values=values or {},
            dry_run=dry_run,
            priority=priority,
            error=error,
            repeated=repeated,
            notes=notes,
            recent=tasks.repo_runs(self.app, repo.name, task.name, limit=TASK_RECENT),
            timeout=timeout_text(task, self.app.config.settings.tasks.timeout_seconds),
            retry=retry_text(task, self.app.config.settings.tasks.max_attempts),
        )

    def schedule_times(self) -> dict[str, Any]:
        """What the schedules' pages need to show times: now, as local time and as stored, and the days."""
        clock = self.app.engine.clock
        now = clock.now()
        return {"now": clock.local(now), "now_iso": to_iso(now), "days": [day.value for day in tasks.Day]}

    def new_schedule(  # noqa: PLR0913 - everything the form shows
        self,
        request: Request,
        repo: tasks.Repo,
        task: tasks.RepoTask,
        form: ScheduleForm,
        *,
        error: str = "",
        code: int = status.HTTP_200_OK,
    ) -> HTMLResponse:
        return self.page(
            request,
            "schedule_new.html",
            code,
            repo=repo,
            task=task,
            fields=fields_for(task.inputs),
            values=form.values,
            form=form,
            error=error,
            action=f"/repos/{quote(repo.name, safe='')}/tasks/{quote(task.name, safe='')}/schedule",
            **self.schedule_times(),
        )

    def schedule(
        self,
        request: Request,
        state: tasks.ScheduleState,
        form: ScheduleForm | None = None,
        *,
        error: str = "",
        code: int = status.HTTP_200_OK,
    ) -> HTMLResponse:
        """A schedule's page. Its form is filled in with `form`, else from the schedule; it's missing when the
        repository or the task is gone."""
        schedule, notes = state.schedule, list[str]()
        task = find_task(self.app, schedule.repo, schedule.task)
        if task is not None and form is None:
            form, notes = stored_form(schedule, task)
        return self.page(
            request,
            "schedule.html",
            code,
            schedule=schedule,
            problem=state.problem,
            task=task,
            fields=[] if task is None else fields_for(task.inputs),
            values={} if form is None else form.values,
            form=form,
            notes=notes,
            error=error,
            inputs=json.dumps(schedule.inputs, indent=2),
            action=f"/schedules/{schedule.schedule_id}",
            **self.schedule_times(),
        )

    def repeat_form(self, request: Request, repo: tasks.Repo, task: tasks.RepoTask, run_id: str) -> HTMLResponse:
        """The task's form filled in from the run `run_id`, or empty, saying so, when it isn't a run of the task."""
        try:
            run = self.app.queue.get(run_id)
        except RunNotFoundError:
            run = None
        if run is None or run_repo(run) != (repo.name, task.name):
            note = f"The run to repeat isn't a run of {repo.name} {task.name}, so the form is empty."
            return self.task_form(request, repo, task, notes=[note])
        filled = prefill(fields_for(task.inputs), run.params.get("inputs", {}))
        notes = left_out(filled, "that run")
        if run.dry_run and not task.supports_dry_run:
            notes.append("That run was a dry run, but this task no longer has one: this would be a real run.")
        return self.task_form(
            request,
            repo,
            task,
            values=filled.values,
            dry_run=run.dry_run and task.supports_dry_run,
            repeated=run,
            notes=notes,
        )


def create_app(app: tasks.App) -> FastAPI:
    server = app.config.settings.server
    web = FastAPI(title=f"{app.config.settings.app.name}", version=__version__, docs_url=None, redoc_url=None)
    add_common_middleware(web, server, operation="web.request")
    web.mount("/static", StaticFiles(directory=STATIC), name="static")
    templates = Jinja2Templates(directory=TEMPLATES)
    templates.env.globals["run_title"] = run_title
    templates.env.globals["run_repo"] = run_repo
    templates.env.globals["run_when"] = run_when
    templates.env.globals["local_time"] = lambda moment: f"{tasks.local_time(app, moment):%a %Y-%m-%d %H:%M}"
    pages = Pages(app=app, templates=templates)
    page = pages.page

    def same_origin(request: Request) -> None:
        sender = request.headers.get("origin") or request.headers.get("referer") or ""
        if urlsplit(sender).hostname not in server.allowed_hosts:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Forms must be posted from this site")

    @web.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> HTMLResponse:
        code = next((code for kind, code in ERROR_STATUS.items() if isinstance(exc, kind)), status.HTTP_400_BAD_REQUEST)
        return page(request, "error.html", code, message=str(exc))

    add_repo_routes(web, pages, Depends(same_origin))
    add_schedule_routes(web, pages, Depends(same_origin))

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
        return templates.TemplateResponse(request, "_poll.html", values)

    @web.get("/runs/{run_id}/output/{stream}", response_class=StreamingResponse)
    def output_file(run_id: str, stream: tasks.OutputStream) -> StreamingResponse:
        return plain_text(tasks.repo_output_text(app, app.queue.get(run_id), stream))

    @web.post("/runs", dependencies=[Depends(same_origin)])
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

    @web.post("/runs/{run_id}/cancel", dependencies=[Depends(same_origin)])
    def cancel(request: Request, run_id: str) -> Response:
        record = app.queue.cancel(run_id, ctx=request_log(request))
        return run_redirect(record.run_id)

    @web.post("/runs/{run_id}/priority", dependencies=[Depends(same_origin)])
    def set_priority(request: Request, run_id: str, priority: Annotated[int, Form()]) -> Response:
        record = app.queue.set_priority(run_id, priority, ctx=request_log(request))
        return run_redirect(record.run_id)

    return web


def add_repo_routes(web: FastAPI, pages: Pages, same_origin: Dependency) -> None:
    """The repositories' pages: the cards, the reload button, a repository's tasks and each task's form."""
    app, page = pages.app, pages.page

    @web.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        repos = app.repos.repos()
        tasks.record_dead_runs(app, request_log(request))
        last_runs = tasks.last_repo_runs(app, [repo.name for repo in repos])
        return page(request, "index.html", repos=repos, loaded_at=app.repos.snapshot().loaded_at, last_runs=last_runs)

    @web.post("/repos/reload", dependencies=[same_origin])
    def reload(request: Request) -> Response:
        snapshot = app.repos.reload()
        request_log(request).info(f"Reloaded {len(snapshot.repos)} repositories", "web.repos.reload")
        return RedirectResponse("/", status.HTTP_303_SEE_OTHER)

    @web.get("/repos/{name}", response_class=HTMLResponse)
    def repo_page(request: Request, name: str) -> HTMLResponse:
        repo = app.repos.get(name)
        tasks.record_dead_runs(app, request_log(request))
        last_runs = tasks.last_task_runs(app, repo.name, [task.name for task in repo.tasks])
        return page(request, "repo.html", repo=repo, groups=by_category(repo.tasks), last_runs=last_runs)

    @web.get("/repos/{name}/tasks/{task_name}", response_class=HTMLResponse)
    def task_page(
        request: Request, name: str, task_name: str, run_id: Annotated[str, Query(alias="from")] = ""
    ) -> HTMLResponse:
        repo = app.repos.get(name)
        task = repo.task(task_name)
        return pages.repeat_form(request, repo, task, run_id) if run_id else pages.task_form(request, repo, task)

    @web.post("/repos/{name}/tasks/{task_name}", dependencies=[same_origin])
    async def queue_task(request: Request, name: str, task_name: str) -> Response:
        repo = app.repos.get(name)
        task = repo.task(task_name)
        posted = await request.form()
        form = {key: value for key, value in posted.items() if isinstance(value, str)}
        values = posted_inputs(form)
        dry_run, priority = form.get("dry_run") == "true", form.get("priority", "")
        try:
            inputs = parse_inputs(fields_for(task.inputs), values)
            record = await run_in_threadpool(
                tasks.queue_repo_task,
                app,
                repo.name,
                task.name,
                inputs,
                ctx=request_log(request),
                priority=read_priority(priority),
                dry_run=dry_run,
                source=SOURCE,
            )
        except InvalidRequestError as exc:  # show the form again, with what was entered
            return await run_in_threadpool(
                pages.task_form,
                request,
                repo,
                task,
                values=values,
                dry_run=dry_run,
                priority=priority,
                error=str(exc),
                code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return run_redirect(record.run_id)


def add_schedule_routes(web: FastAPI, pages: Pages, same_origin: Dependency) -> None:
    """The schedules' pages, and the form that schedules a repository's task."""
    app = pages.app

    @web.get("/schedules", response_class=HTMLResponse)
    def schedules_page(request: Request) -> HTMLResponse:
        tasks.record_dead_runs(app, request_log(request))
        return pages.page(request, "schedules.html", states=tasks.schedules(app), **pages.schedule_times())

    @web.get("/schedules/{schedule_id}", response_class=HTMLResponse)
    def schedule_page(request: Request, schedule_id: int) -> HTMLResponse:
        tasks.record_dead_runs(app, request_log(request))
        return pages.schedule(request, tasks.get_schedule(app, schedule_id))

    @web.get("/repos/{name}/tasks/{task_name}/schedule", response_class=HTMLResponse)
    def new_schedule_page(request: Request, name: str, task_name: str) -> HTMLResponse:
        repo = app.repos.get(name)
        return pages.new_schedule(request, repo, repo.task(task_name), ScheduleForm())

    @web.post("/repos/{name}/tasks/{task_name}/schedule", dependencies=[same_origin])
    async def create_schedule(request: Request, name: str, task_name: str) -> Response:
        repo = app.repos.get(name)
        task = repo.task(task_name)
        form = await read_schedule_form(request)

        def create() -> Response:
            try:
                state = tasks.create_schedule(
                    app,
                    repo.name,
                    task.name,
                    parse_inputs(fields_for(task.inputs), form.values),
                    timing=form.timing(),
                    ctx=request_log(request),
                    dry_run=form.dry_run,
                )
            except InvalidRequestError as exc:  # show the form again, with what was entered
                code = status.HTTP_422_UNPROCESSABLE_CONTENT
                return pages.new_schedule(request, repo, task, form, error=str(exc), code=code)
            return schedule_redirect(state.schedule.schedule_id)

        return await run_in_threadpool(create)

    @web.post("/schedules/{schedule_id}", dependencies=[same_origin])
    async def change_schedule(request: Request, schedule_id: int) -> Response:
        form = await read_schedule_form(request)

        def change() -> Response:
            state = tasks.get_schedule(app, schedule_id)
            task = app.repos.get(state.schedule.repo).task(state.schedule.task)
            try:
                tasks.change_schedule(
                    app,
                    schedule_id,
                    ctx=request_log(request),
                    inputs=parse_inputs(fields_for(task.inputs), form.values),
                    dry_run=form.dry_run,
                    timing=form.timing(),
                )
            except InvalidRequestError as exc:
                code = status.HTTP_422_UNPROCESSABLE_CONTENT
                return pages.schedule(request, state, form, error=str(exc), code=code)
            return schedule_redirect(schedule_id)

        return await run_in_threadpool(change)

    @web.post("/schedules/{schedule_id}/pause", dependencies=[same_origin])
    def pause(request: Request, schedule_id: int) -> Response:
        tasks.change_schedule(app, schedule_id, ctx=request_log(request), enabled=False)
        return schedule_redirect(schedule_id)

    @web.post("/schedules/{schedule_id}/resume", dependencies=[same_origin])
    def resume(request: Request, schedule_id: int) -> Response:
        tasks.change_schedule(app, schedule_id, ctx=request_log(request), enabled=True)
        return schedule_redirect(schedule_id)

    @web.post("/schedules/{schedule_id}/delete", dependencies=[same_origin])
    def delete(request: Request, schedule_id: int) -> Response:
        tasks.delete_schedule(app, schedule_id, ctx=request_log(request))
        return RedirectResponse("/schedules", status.HTTP_303_SEE_OTHER)


async def read_schedule_form(request: Request) -> ScheduleForm:
    posted = await request.form()
    form = {key: value for key, value in posted.items() if isinstance(value, str)}
    return ScheduleForm.posted(form, [day for day in posted.getlist("day") if isinstance(day, str)])


def stored_form(schedule: tasks.Schedule, task: tasks.RepoTask) -> tuple[ScheduleForm, list[str]]:
    """The form filled in from the schedule, and notes on what it couldn't be filled in with."""
    filled = prefill(fields_for(task.inputs), schedule.inputs)
    notes = [f"{note} Saving drops it." for note in left_out(filled, "this schedule")]
    if schedule.dry_run and not task.supports_dry_run:
        notes.append("This schedule was for dry runs, but the task no longer has one: saving makes it real runs.")
    timing, empty = schedule.timing, ScheduleForm()
    form = ScheduleForm(
        values=filled.values,
        dry_run=schedule.dry_run and task.supports_dry_run,
        every=timing.every,
        minute=empty.minute if timing.minute is None else str(timing.minute),
        at=timing.at or empty.at,
        days=timing.days,
    )
    return form, notes


def left_out(filled: Prefill, source: str) -> list[str]:
    """What a form couldn't be filled in with from `source`, one sentence each."""
    notes = [f"{name} is no longer an input of this task, so it was left out." for name in filled.removed]
    return notes + [f"{name} can't be entered here as {source} had it, so it was left out." for name in filled.changed]


def find_task(app: tasks.App, repo: str, task: str) -> tasks.RepoTask | None:
    """The repository's task, or None when either isn't there or the repositories can't be read."""
    try:
        return app.repos.get(repo).task(task)
    except RepoNotFoundError, UnknownTaskError, RepoCatalogError:
        return None


def stored_schedule(app: tasks.App, run: RunRecord) -> int | None:
    """The ID of the schedule that queued the run, None when nothing or a deleted schedule did."""
    schedule_id = tasks.schedule_of(run)
    try:
        return None if schedule_id is None else tasks.get_schedule(app, schedule_id).schedule.schedule_id
    except ScheduleNotFoundError:
        return None


def schedule_redirect(schedule_id: int) -> RedirectResponse:
    return RedirectResponse(f"/schedules/{schedule_id}", status.HTTP_303_SEE_OTHER)


def timeout_text(task: tasks.RepoTask, default: float) -> str:
    """How long the task may run, and whether the task or ActionHub's setting (`default`) says so. 0: no limit."""
    own = task.timeout_seconds
    seconds = default if own is None else own
    limit = f"stopped after {seconds:g} s" if seconds else "no limit"
    return f"{limit} ({'ActionHub default' if own is None else 'set by the task'})"


def retry_text(task: tasks.RepoTask, default: int) -> str:
    """What happens after the task's command has run and timed out, failed or crashed."""
    attempts = task.retry.max_attempts or default
    if not task.retry.safe:
        return "not run again automatically (the task doesn't say that's safe)"
    if attempts == 1:
        return "not run again automatically (ActionHub allows one attempt)"
    return f"run again automatically, up to {attempts} attempts in all"


def by_category(repo_tasks: Sequence[tasks.RepoTask]) -> list[tuple[str, list[tasks.RepoTask]]]:
    """The tasks grouped by category, the categories by name, then the tasks without one under OTHER."""
    groups: dict[str, list[tasks.RepoTask]] = {}
    for task in repo_tasks:
        groups.setdefault(task.category or OTHER, []).append(task)
    return sorted(groups.items(), key=lambda group: (group[0] == OTHER, group[0].lower()))


def read_priority(text: str) -> int | None:
    """A form's priority; None when it was left empty."""
    if not text.strip():
        return None
    try:
        priority = int(text)
    except ValueError as exc:
        raise InvalidRequestError(f"Priority {text!r} isn't a whole number") from exc
    if abs(priority) > MAX_PRIORITY:
        raise InvalidRequestError(f"Priority {text!r} is too large")
    return priority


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


def run_when(run: RunRecord) -> str:
    """When the run's status began, to the minute: `2026-12-12 10:00 UTC`."""
    started = None if run.status is RunStatus.QUEUED else run.started_at  # a queued retry has its last attempt's
    moment = run.finished_at or started or run.created_at
    return f"{moment[:16].replace('T', ' ')} UTC"


def run_repo(run: RunRecord) -> tuple[str, str] | None:
    """(repository, task) of a repository task run, else None."""
    if run.task != tasks.REPO_TASK:
        return None
    return str(run.params.get("repo", "")), str(run.params.get("task", ""))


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


def run_title(run: RunRecord) -> str:
    """What a run ran: the task, or for a repository task run, the repository and its task."""
    repo = run_repo(run)
    return f"{repo[0]} · {repo[1]}" if repo else run.task


def run_redirect(run_id: str) -> RedirectResponse:
    """Redirect to a run's page on this site. The ID is the stored one, quoted, so the target is always a local
    path under /runs/."""
    return RedirectResponse(f"/runs/{quote(run_id, safe='')}", status.HTTP_303_SEE_OTHER)
