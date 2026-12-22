"""The schedules' pages, and the form that schedules a repository's task."""

from fastapi import FastAPI, Request, status
from fastapi.params import Depends as Dependency
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from project_action_hub import tasks
from project_action_hub.core.exceptions import InvalidRequestError
from project_action_hub.interfaces.http import request_log
from project_action_hub.interfaces.web.forms import fields_for, parse_inputs
from project_action_hub.interfaces.web.pages import Pages
from project_action_hub.interfaces.web.schedule_form import ScheduleForm, read_schedule_form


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


def schedule_redirect(schedule_id: int) -> RedirectResponse:
    return RedirectResponse(f"/schedules/{schedule_id}", status.HTTP_303_SEE_OTHER)
