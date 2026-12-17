"""The web UI: the queue and recent runs, a form to queue a run, and a page per run with its steps, a cancel button
and a priority form.

Forms post back to the same origin only: a POST whose Origin (or Referer) isn't one of server.allowed_hosts is
refused, so another site can't make the browser queue or cancel runs.
"""

import json
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from project_action_hub import __version__, tasks
from project_action_hub.core.exceptions import AppError, InvalidRunStateError, RunNotFoundError, UnknownTaskError
from project_action_hub.core.tasking import InvalidRequestError, RunStatus
from project_action_hub.interfaces.http import add_common_middleware, request_log

SOURCE = "web"
TEMPLATES = Path(__file__).parent / "templates"
RECENT = 25
ERROR_STATUS: dict[type[AppError], int] = {
    UnknownTaskError: status.HTTP_404_NOT_FOUND,
    RunNotFoundError: status.HTTP_404_NOT_FOUND,
    InvalidRunStateError: status.HTTP_409_CONFLICT,
    InvalidRequestError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


def create_app(app: tasks.App) -> FastAPI:
    server = app.config.settings.server
    web = FastAPI(title=f"{app.config.settings.app.name}", version=__version__, docs_url=None, redoc_url=None)
    add_common_middleware(web, server, operation="web.request")
    templates = Jinja2Templates(directory=TEMPLATES)
    common = {"app_name": app.config.settings.app.name, "environment": app.config.environment.value}

    def page(request: Request, name: str, code: int = status.HTTP_200_OK, **values: Any) -> HTMLResponse:
        context = {**common, "tracking_id": request_log(request).tracking_id, **values}
        return templates.TemplateResponse(request, name, context, status_code=code)

    def same_origin(request: Request) -> None:
        sender = request.headers.get("origin") or request.headers.get("referer") or ""
        if urlsplit(sender).hostname not in server.allowed_hosts:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Forms must be posted from this site")

    @web.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> HTMLResponse:
        code = next((code for kind, code in ERROR_STATUS.items() if isinstance(exc, kind)), status.HTTP_400_BAD_REQUEST)
        return page(request, "error.html", code, message=str(exc))

    @web.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return page(
            request,
            "index.html",
            running=app.queue.running(),
            queued=app.queue.queued(),
            recent=[
                r for r in app.queue.history(limit=RECENT) if r.status not in (RunStatus.QUEUED, RunStatus.RUNNING)
            ],
            tasks=app.queue.tasks(),
        )

    @web.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str) -> HTMLResponse:
        record = app.queue.get(run_id)
        return page(
            request,
            "run.html",
            run=record,
            steps=app.queue.steps(run_id),
            params=json.dumps(record.params, indent=2),
            result=None if record.result is None else json.dumps(record.result, indent=2),
        )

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
        try:
            chosen = int(priority) if priority.strip() else None
        except ValueError as exc:
            raise InvalidRequestError(f"Priority {priority!r} isn't a whole number") from exc
        record = app.queue.submit(
            task,
            values,
            ctx=request_log(request),
            scope=scope.strip() or None,
            priority=chosen,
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


def run_redirect(run_id: str) -> RedirectResponse:
    """Redirect to a run's page on this site. The ID is the stored one, quoted, so the target is always a local
    path under /runs/."""
    return RedirectResponse(f"/runs/{quote(run_id, safe='')}", status.HTTP_303_SEE_OTHER)
