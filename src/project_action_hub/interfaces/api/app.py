"""The HTTP API (JSON): queue runs, read them and their steps, cancel them, change their priority.

    GET   /health                 no token needed
    GET   /tasks
    POST  /runs                   {"task", "params", "scope", "priority", "dry_run"}  → 201 and the run
    GET   /runs?status=&task=&limit=
    GET   /runs/queue             running runs, then queued runs in start order
    GET   /runs/{run_id}          the run and its steps
    POST  /runs/{run_id}/cancel
    PATCH /runs/{run_id}          {"priority"}

With server.api_token set, every call but /health needs `Authorization: Bearer <token>`. Errors are
{"error", "detail", "tracking_id"} with 404 (unknown task or run), 409 (the run's state forbids it) or 422 (bad input).
"""

import dataclasses
import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from project_action_hub import __version__, tasks
from project_action_hub.core.exceptions import (
    AppError,
    ConfigError,
    InvalidRunStateError,
    RunNotFoundError,
    UnknownTaskError,
)
from project_action_hub.core.tasking import InvalidRequestError, RunRecord, RunStatus, StepRecord
from project_action_hub.interfaces.http import add_common_middleware, request_log

SOURCE = "api"
ERROR_STATUS: dict[type[AppError], int] = {
    UnknownTaskError: status.HTTP_404_NOT_FOUND,
    RunNotFoundError: status.HTTP_404_NOT_FOUND,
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
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "environment": app.config.environment.value}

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
        run_status: Annotated[RunStatus | None, Query(alias="status")] = None,
        task: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[dict[str, Any]]:
        return [run_json(record) for record in app.queue.history(status=run_status, task=task, limit=limit)]

    @router.get("/runs/queue")
    def queue() -> list[dict[str, Any]]:
        return [run_json(record) for record in (*app.queue.running(), *app.queue.queued())]

    @router.get("/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        record = app.queue.get(run_id)
        return run_json(record, app.queue.steps(run_id))

    @router.post("/runs/{run_id}/cancel")
    def cancel(run_id: str, request: Request) -> dict[str, Any]:
        return run_json(app.queue.cancel(run_id, ctx=request_log(request)))

    @router.patch("/runs/{run_id}")
    def set_priority(run_id: str, body: PriorityRequest, request: Request) -> dict[str, Any]:
        return run_json(app.queue.set_priority(run_id, body.priority, ctx=request_log(request)))

    api.include_router(router)
    return api


def run_json(record: RunRecord, steps: list[StepRecord] | None = None) -> dict[str, Any]:
    body = dataclasses.asdict(record)
    if steps is not None:
        body["steps"] = [dataclasses.asdict(step) for step in steps]
    return body
