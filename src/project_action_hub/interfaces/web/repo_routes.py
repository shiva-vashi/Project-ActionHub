"""The repositories' pages: the cards, a repository's tasks, and the form that queues a task."""

from collections.abc import Sequence
from typing import Annotated

from fastapi import FastAPI, Query, Request, status
from fastapi.params import Depends as Dependency
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from project_action_hub import tasks
from project_action_hub.core.exceptions import InvalidRequestError
from project_action_hub.interfaces.http import request_log
from project_action_hub.interfaces.web.forms import fields_for, parse_inputs, posted_inputs, read_priority
from project_action_hub.interfaces.web.pages import Pages
from project_action_hub.interfaces.web.run_info import SOURCE, run_redirect

OTHER = "Other"  # the group of tasks without a category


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


def by_category(repo_tasks: Sequence[tasks.RepoTask]) -> list[tuple[str, list[tasks.RepoTask]]]:
    """The tasks grouped by category, the categories by name, then the tasks without one under OTHER."""
    groups: dict[str, list[tasks.RepoTask]] = {}
    for task in repo_tasks:
        groups.setdefault(task.category or OTHER, []).append(task)
    return sorted(groups.items(), key=lambda group: (group[0] == OTHER, group[0].lower()))
