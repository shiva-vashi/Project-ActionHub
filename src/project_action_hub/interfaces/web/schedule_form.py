"""A schedule's form: what it shows, read from a posted form or filled in from a stored schedule."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from fastapi import Request

from project_action_hub import tasks
from project_action_hub.interfaces.web.forms import fields_for, left_out, posted_inputs, prefill


@dataclass(frozen=True)
class ScheduleForm:
    """What a schedule's form shows, as entered."""

    values: dict[str, str] = field(default_factory=dict)  # the inputs
    dry_run: bool = False
    every: str = "daily"
    minute: str = "0"
    at: str = "06:00"
    days: tuple[str, ...] = ()

    @classmethod
    def posted(cls, form: Mapping[str, str], days: Sequence[str]) -> ScheduleForm:
        return cls(
            values=posted_inputs(form),
            dry_run=form.get("dry_run") == "true",
            every=form.get("every", ""),
            minute=form.get("minute", ""),
            at=form.get("at", ""),
            days=tuple(days),
        )

    def timing(self) -> tasks.Timing:
        """The times, from the fields that belong to `every`: the form posts the others too. Raises
        InvalidRequestError."""
        entered = {"minute": self.minute.strip() or None, "at": self.at.strip() or None, "days": self.days}
        return tasks.check_timing(
            {"every": self.every, **{name: entered[name] for name in tasks.timing_fields(self.every)}}
        )


async def read_schedule_form(request: Request) -> ScheduleForm:
    posted = await request.form()
    form = {key: value for key, value in posted.items() if isinstance(value, str)}
    return ScheduleForm.posted(form, [day for day in posted.getlist("day") if isinstance(day, str)])


def stored_form(schedule: tasks.Schedule, task: tasks.RepoTask) -> tuple[ScheduleForm, list[str]]:
    """The form filled in from the schedule, and notes on what it couldn't be filled in with."""
    filled = prefill(fields_for(task.inputs), schedule.inputs)
    notes = [f"{note} Saving drops it." for note in left_out(filled, "this schedule")]
    if schedule.dry_run and not task.supports_dry_run:
        notes.append("This schedule was for dry runs, but the task no longer has one: saving makes it real runs.")
    timing, empty = schedule.timing, ScheduleForm()
    form = ScheduleForm(
        values=filled.values,
        dry_run=schedule.dry_run and task.supports_dry_run,
        every=timing.every,
        minute=empty.minute if timing.minute is None else str(timing.minute),
        at=timing.at or empty.at,
        days=timing.days,
    )
    return form, notes
