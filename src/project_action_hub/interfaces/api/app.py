"""The HTTP API (JSON): queue runs of the app's tasks and of the onboarded repositories' tasks, read them, their steps
and their progress, cancel them, change their priority.

    GET   /health                         no token needed; "workers" is how many are running
    GET   /tasks
    POST  /runs                           {"task", "params", "scope", "priority", "dry_run"}  → 201 and the run
    GET   /runs?status=&task=&limit=
    GET   /runs/queue                     running runs, then queued runs in start order
    GET   /runs/{run_id}                  the run, its steps and, for a repository task, its progress
    GET   /runs/{run_id}/output/{stream}  what a repository task's command printed: stdout or stderr, as plain text
    POST  /runs/{run_id}/cancel
    PATCH /runs/{run_id}                  {"priority"}
    GET   /repos                          the onboarded repositories and their tasks
    GET   /repos/{repo}
    POST  /repos/reload                   read repos.json and the manifests again
    POST  /repos/{repo}/tasks/{task}      {"inputs", "priority", "dry_run"}  → 201 and the run

With server.api_token set, every call but /health needs `Authorization: Bearer <token>`. Errors are
{"error", "detail", "tracking_id"} with 404 (unknown task, run or repository, or no such output), 409 (the run's
state forbids it), 422 (bad input) or 503 (the repositories can't be read).

The calls that read runs first record any whose worker and process are both gone as abandoned.
"""

import dataclasses
import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from project_action_hub import __version__, tasks
from project_action_hub.core.exceptions import (
    AppError,
    ConfigError,
    InvalidRunStateError,
    OutputNotFoundError,
    RepoCatalogError,
    RepoNotFoundError,
    RunNotFoundError,
    UnknownTaskError,
)
from project_action_hub.core.tasking import InvalidRequestError, RunRecord, RunStatus, StepRecord
from project_action_hub.interfaces.http import add_common_middleware, plain_text, request_log

SOURCE = "api"
ERROR_STATUS: dict[type[AppError], int] = {
    UnknownTaskError: status.HTTP_404_NOT_FOUND,
    RunNotFoundError: status.HTTP_404_NOT_FOUND,
    RepoNotFoundError: status.HTTP_404_NOT_FOUND,
    OutputNotFoundError: status.HTTP_404_NOT_FOUND,
    RepoCatalogError: status.HTTP_503_SERVICE_UNAVAILABLE,
    InvalidRunStateError: status.HTTP_409_CONFLICT,
    InvalidRequestError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ConfigError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


class SubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    scope: str | None = None
    priority: int | None = None
    dry_run: bool = False


class RepoTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inputs: dict[str, Any] = Field(default_factory=dict)
    priority: int | None = None
    dry_run: bool = False


class PriorityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priority: int


def create_app(app: tasks.App) -> FastAPI:
    server = app.config.settings.server
    api = FastAPI(title=f"{app.config.settings.app.name} API", version=__version__)
    add_common_middleware(api, server, operation="api.request")

    def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
        if not server.api_token:
            return
        scheme, _, given = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(given.encode(), server.api_token.encode()):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "A valid bearer token is required", {"WWW-Authenticate": "Bearer"}
            )

    @api.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        code = next((code for kind, code in ERROR_STATUS.items() if isinstance(exc, kind)), status.HTTP_400_BAD_REQUEST)
        body = {"error": type(exc).__name__, "detail": str(exc), "tracking_id": request_log(request).tracking_id}
        return JSONResponse(body, status_code=code)

    @api.get("/health")
    def health() -> dict[str, str | int]:
        # Open to anyone: a count of workers, never their IDs, which hold the host's name.
        return {
            "status": "ok",
            "version": __version__,
            "environment": app.config.environment.value,
            "workers": tasks.worker_count(app),
        }

    router = APIRouter(dependencies=[Depends(authorize)])

    @router.get("/tasks")
    def list_tasks() -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "help": spec.help,
                "needs_scope": spec.needs_scope,
                "exclusive": spec.exclusive,
                "supports_dry_run": spec.supports_dry_run,
                "params": spec.params.model_json_schema(),
            }
            for spec in app.queue.tasks()
        ]

    @router.post("/runs", status_code=status.HTTP_201_CREATED)
    def submit(body: SubmitRequest, request: Request) -> dict[str, Any]:
        record = app.queue.submit(
            body.task,
            body.params,
            ctx=request_log(request),
            scope=body.scope,
            priority=body.priority,
            dry_run=body.dry_run,
            source=SOURCE,
        )
        return run_json(record)

    @router.get("/runs")
    def list_runs(
        request: Request,
        run_status: Annotated[RunStatus | None, Query(alias="status")] = None,
        task: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[dict[str, Any]]:
        tasks.record_dead_runs(app, request_log(request))
        statuses = [run_status] if run_status else []
        return [run_json(record) for record in app.queue.history(statuses=statuses, task=task, limit=limit)]

    @router.get("/runs/queue")
    def queue(request: Request) -> list[dict[str, Any]]:
        tasks.record_dead_runs(app, request_log(request))
        return [run_json(record) for record in (*app.queue.running(), *app.queue.queued())]

    @router.get("/runs/{run_id}")
    def get_run(run_id: str, request: Request) -> dict[str, Any]:
        tasks.record_dead_runs(app, request_log(request))
        record = app.queue.get(run_id)
        body = run_json(record, app.queue.steps(run_id))
        progress = tasks.repo_progress(app, run_id)
        body["progress"] = None if progress is None else dataclasses.asdict(progress)
        return body

    @router.get("/runs/{run_id}/output/{stream}", response_class=StreamingResponse)
    def get_output(run_id: str, stream: tasks.OutputStream) -> StreamingResponse:
        return plain_text(tasks.repo_output_text(app, app.queue.get(run_id), stream))

    @router.post("/runs/{run_id}/cancel")
    def cancel(run_id: str, request: Request) -> dict[str, Any]:
        return run_json(app.queue.cancel(run_id, ctx=request_log(request)))

    @router.patch("/runs/{run_id}")
    def set_priority(run_id: str, body: PriorityRequest, request: Request) -> dict[str, Any]:
        return run_json(app.queue.set_priority(run_id, body.priority, ctx=request_log(request)))

    @router.get("/repos")
    def list_repos() -> list[dict[str, Any]]:
        return [repo_json(repo) for repo in app.repos.repos()]

    @router.post("/repos/reload")
    def reload_repos(request: Request) -> dict[str, Any]:
        snapshot = app.repos.reload()
        request_log(request).info(f"Reloaded {len(snapshot.repos)} repositories", "api.repos.reload")
        return {"loaded_at": snapshot.loaded_at.isoformat(), "repos": [repo_json(repo) for repo in snapshot.repos]}

    @router.get("/repos/{name}")
    def get_repo(name: str) -> dict[str, Any]:
        return repo_json(app.repos.get(name))

    @router.post("/repos/{name}/tasks/{task}", status_code=status.HTTP_201_CREATED)
    def queue_repo_task(name: str, task: str, body: RepoTaskRequest, request: Request) -> dict[str, Any]:
        record = tasks.queue_repo_task(
            app,
            name,
            task,
            body.inputs,
            ctx=request_log(request),
            priority=body.priority,
            dry_run=body.dry_run,
            source=SOURCE,
        )
        return run_json(record)

    api.include_router(router)
    return api


def repo_json(repo: tasks.Repo) -> dict[str, Any]:
    """An onboarded repository and its tasks; a task's `inputs` is its JSON Schema, for building a form."""
    return {
        "name": repo.name,
        "path": str(repo.path),
        "manifest_path": str(repo.manifest_path),
        "onboarded": repo.onboarded,
        "description": repo.description,
        "ok": repo.ok,
        "problems": list(repo.problems),
        "tasks": [dataclasses.asdict(task) for task in repo.tasks],
    }


def run_json(record: RunRecord, steps: list[StepRecord] | None = None) -> dict[str, Any]:
    body = dataclasses.asdict(record)
    if steps is not None:
        body["steps"] = [dataclasses.asdict(step) for step in steps]
    return body
