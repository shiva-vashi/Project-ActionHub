"""The API's calls about tasks and runs: /tasks and /runs."""

import dataclasses
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import StreamingResponse

from project_action_hub import tasks
from project_action_hub.core.tasking import RunStatus
from project_action_hub.interfaces.api.bodies import PriorityRequest, SubmitRequest, run_json
from project_action_hub.interfaces.http import plain_text, request_log

SOURCE = "api"  # what queued a run submitted here


def add_run_routes(router: APIRouter, app: tasks.App) -> None:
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
