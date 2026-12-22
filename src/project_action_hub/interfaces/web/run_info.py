"""What the pages and routes share about runs: how a run is named and dated, which repository's task it ran, and the
redirect to its page."""

from urllib.parse import quote

from fastapi import status
from fastapi.responses import RedirectResponse

from project_action_hub import tasks
from project_action_hub.core.tasking import RunRecord, RunStatus

SOURCE = "web"  # what queued a run submitted here


def run_title(run: RunRecord) -> str:
    """What a run ran: the task, or for a repository task run, the repository and its task."""
    repo = run_repo(run)
    return f"{repo[0]} · {repo[1]}" if repo else run.task


def run_repo(run: RunRecord) -> tuple[str, str] | None:
    """(repository, task) of a repository task run, else None."""
    if not tasks.is_repo_task(run):
        return None
    return str(run.params.get("repo", "")), str(run.params.get("task", ""))


def run_when(run: RunRecord) -> str:
    """When the run's status began, to the minute: `2026-12-12 10:00 UTC`."""
    started = None if run.status is RunStatus.QUEUED else run.started_at  # a queued retry has its last attempt's
    moment = run.finished_at or started or run.created_at
    return f"{moment[:16].replace('T', ' ')} UTC"


def run_redirect(run_id: str) -> RedirectResponse:
    """Redirect to a run's page on this site. The ID is the stored one, quoted, so the target is always a local
    path under /runs/."""
    return RedirectResponse(f"/runs/{quote(run_id, safe='')}", status.HTTP_303_SEE_OTHER)
