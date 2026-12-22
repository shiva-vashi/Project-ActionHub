"""The API's calls about the onboarded repositories: /repos, and queueing a run of one's task."""

from typing import Any

from fastapi import APIRouter, Request, status

from project_action_hub import tasks
from project_action_hub.interfaces.api.bodies import RepoTaskRequest, repo_json, run_json
from project_action_hub.interfaces.api.run_routes import SOURCE
from project_action_hub.interfaces.http import request_log


def add_repo_routes(router: APIRouter, app: tasks.App) -> None:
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
