"""The API's calls about schedules: /schedules."""

from typing import Any

from fastapi import APIRouter, Request, status

from project_action_hub import tasks
from project_action_hub.interfaces.api.bodies import ScheduleChange, ScheduleRequest
from project_action_hub.interfaces.http import request_log


def add_schedule_routes(router: APIRouter, app: tasks.App) -> None:
    @router.get("/schedules")
    def list_schedules(request: Request) -> list[dict[str, Any]]:
        tasks.record_dead_runs(app, request_log(request))
        return [state.as_dict() for state in tasks.schedules(app)]

    @router.post("/schedules", status_code=status.HTTP_201_CREATED)
    def create_schedule(body: ScheduleRequest, request: Request) -> dict[str, Any]:
        state = tasks.create_schedule(
            app,
            body.repo,
            body.task,
            body.inputs,
            timing=body.timing,
            ctx=request_log(request),
            dry_run=body.dry_run,
            enabled=body.enabled,
        )
        return state.as_dict()

    @router.get("/schedules/{schedule_id}")
    def get_schedule(schedule_id: int, request: Request) -> dict[str, Any]:
        tasks.record_dead_runs(app, request_log(request))
        return tasks.get_schedule(app, schedule_id).as_dict()

    @router.patch("/schedules/{schedule_id}")
    def change_schedule(schedule_id: int, body: ScheduleChange, request: Request) -> dict[str, Any]:
        state = tasks.change_schedule(
            app,
            schedule_id,
            ctx=request_log(request),
            inputs=body.inputs,
            dry_run=body.dry_run,
            timing=body.timing,
            enabled=body.enabled,
        )
        return state.as_dict()

    @router.delete("/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_schedule(schedule_id: int, request: Request) -> None:
        tasks.delete_schedule(app, schedule_id, ctx=request_log(request))
