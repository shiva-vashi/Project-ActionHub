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
    GET   /schedules                      the schedules, each with its next run, last run, last skip and problem
    POST  /schedules                      {"repo", "task", "inputs", "dry_run", "timing", "enabled"}  → 201 and it
    GET   /schedules/{id}
    PATCH /schedules/{id}                 any of {"inputs", "dry_run", "timing", "enabled"}; enabled false pauses it
    DELETE /schedules/{id}                → 204

With server.api_token set, every call but /health needs `Authorization: Bearer <token>`. Errors are
{"error", "detail", "tracking_id"} with 404 (unknown task, run, repository or schedule, or no such output), 409 (the
run's state forbids it), 422 (bad input) or 503 (the repositories can't be read).

The calls that read runs first record any whose worker and process are both gone as abandoned.
"""

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from project_action_hub import __version__, tasks
from project_action_hub.core.exceptions import AppError
from project_action_hub.interfaces.api.repo_routes import add_repo_routes
from project_action_hub.interfaces.api.run_routes import add_run_routes
from project_action_hub.interfaces.api.schedule_routes import add_schedule_routes
from project_action_hub.interfaces.http import add_common_middleware, error_status, request_log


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
        body = {"error": type(exc).__name__, "detail": str(exc), "tracking_id": request_log(request).tracking_id}
        return JSONResponse(body, status_code=error_status(exc))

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

    add_run_routes(router, app)
    add_repo_routes(router, app)
    add_schedule_routes(router, app)
    api.include_router(router)
    return api
