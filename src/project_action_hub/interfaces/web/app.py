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

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from project_action_hub import __version__, tasks
from project_action_hub.core.exceptions import AppError
from project_action_hub.interfaces.http import add_common_middleware, error_status
from project_action_hub.interfaces.web.pages import Pages
from project_action_hub.interfaces.web.repo_routes import add_repo_routes
from project_action_hub.interfaces.web.run_info import run_repo, run_title, run_when
from project_action_hub.interfaces.web.run_routes import add_run_routes
from project_action_hub.interfaces.web.schedule_routes import add_schedule_routes

TEMPLATES = Path(__file__).parent / "templates"
STATIC = Path(__file__).parent / "static"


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

    def same_origin(request: Request) -> None:
        sender = request.headers.get("origin") or request.headers.get("referer") or ""
        if urlsplit(sender).hostname not in server.allowed_hosts:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Forms must be posted from this site")

    @web.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> HTMLResponse:
        return pages.page(request, "error.html", error_status(exc), message=str(exc))

    add_repo_routes(web, pages, Depends(same_origin))
    add_schedule_routes(web, pages, Depends(same_origin))
    add_run_routes(web, pages, Depends(same_origin))

    return web
