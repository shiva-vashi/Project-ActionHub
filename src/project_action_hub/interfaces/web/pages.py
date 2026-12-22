"""Pages: renders the web UI's pages, and the texts only they show."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastapi import Request, status
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from project_action_hub import tasks
from project_action_hub.core.clock import to_iso
from project_action_hub.core.exceptions import RepoCatalogError, RepoNotFoundError, RunNotFoundError, UnknownTaskError
from project_action_hub.core.tasking import RunRecord
from project_action_hub.interfaces.http import request_log
from project_action_hub.interfaces.web.forms import fields_for, left_out, prefill
from project_action_hub.interfaces.web.run_info import run_repo
from project_action_hub.interfaces.web.schedule_form import ScheduleForm, stored_form

TASK_RECENT = 5  # a task's latest runs its form page lists
SECTIONS = {
    "runs.html": "runs",
    "run.html": "runs",
    "schedules.html": "schedules",
    "schedule.html": "schedules",
}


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
        """What the schedules' pages need to show times: now, as local time and as stored, the days, the kinds
        of schedule, and which of them each time field is shown for."""
        now = tasks.current_time(self.app)
        shown_for = {
            name: " ".join(every for every in tasks.Every if name in tasks.timing_fields(every))
            for name in ("minute", "days", "at")
        }
        return {
            "now": now,
            "now_iso": to_iso(now),
            "days": [day.value for day in tasks.Day],
            "shown_for": shown_for,
            "kinds": [(every.value, tasks.timing_label(every)) for every in tasks.Every],
        }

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
        filled = prefill(fields_for(task.inputs), tasks.repo_inputs_of(run))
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


def find_task(app: tasks.App, repo: str, task: str) -> tasks.RepoTask | None:
    """The repository's task, or None when either isn't there or the repositories can't be read."""
    try:
        return app.repos.get(repo).task(task)
    except RepoNotFoundError, UnknownTaskError, RepoCatalogError:
        return None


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
