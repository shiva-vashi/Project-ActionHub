"""When a schedule's runs are due: every hour, every day or on chosen days of the week, in the machine's local time.

A due time is one moment, whatever the clocks do. On the day they change, a daily or weekly time still gives exactly
one: a time that doesn't exist that day is due as much later as the clocks moved (02:30 becomes 03:30), and one that
happens twice is due the first time. An hourly schedule goes by real hours, so the clocks never make it skip or repeat
one.

The caller gives `local`, which turns a moment into local time (Clock.local). All the zone's rules come from it, so
nothing here needs time zone data.
"""

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

type ToLocal = Callable[[datetime], datetime]

HOUR_MINUTES = 60
WEEK_DAYS = 7


class Every(StrEnum):
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"


class Day(StrEnum):
    """The days of the week, in date.weekday() order."""

    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"


WEEK = tuple(Day)

# Every kind of schedule → the fields of Timing it needs. It takes no other.
FIELDS: dict[str, tuple[str, ...]] = {
    Every.HOURLY: ("minute",),
    Every.DAILY: ("at",),
    Every.WEEKLY: ("at", "days"),
}


def timing_fields(every: str) -> tuple[str, ...]:
    """The fields of Timing that belong to `every`; none for a value that isn't an Every."""
    return FIELDS.get(every, ())


class Timing(BaseModel):
    """Hourly at `minute`, daily at `at`, or weekly on `days` at `at`. A field that doesn't belong is refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    every: Every
    minute: int | None = Field(default=None, ge=0, le=59, description="Hourly: the minute of each hour")
    at: Annotated[str | None, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")] = Field(
        default=None, description="Daily and weekly: the local time, HH:MM"
    )
    days: tuple[Day, ...] = Field(default=(), description="Weekly: the days")

    @field_validator("days")
    @classmethod
    def _in_week_order(cls, value: tuple[Day, ...]) -> tuple[Day, ...]:
        return tuple(day for day in WEEK if day in value)

    @model_validator(mode="after")
    def _fits(self) -> Self:
        wanted = timing_fields(self.every)
        given = {"minute": self.minute is not None, "at": self.at is not None, "days": bool(self.days)}
        for name, there in given.items():
            if there != (name in wanted):
                raise ValueError(f"{self.every} {'needs' if name in wanted else 'takes no'} {name}")
        return self

    def describe(self) -> str:
        """In words: `hourly at minute 05`, `daily at 06:30`, `weekly on Mon, Thu at 06:30`."""
        if self.every is Every.HOURLY:
            return f"hourly at minute {self.minute:02d}"
        if self.every is Every.DAILY:
            return f"daily at {self.at}"
        return f"weekly on {', '.join(day.capitalize() for day in self.days)} at {self.at}"

    def next_after(self, moment: datetime, local: ToLocal) -> datetime:
        """The first due time later than `moment`, in UTC."""
        moment = moment.astimezone(UTC)
        due = self._hourly(moment, local) if self.every is Every.HOURLY else self._on_days(moment, local)
        return next(time for time in due if time > moment)

    def latest_at(self, moment: datetime, local: ToLocal) -> datetime:
        """The last due time that isn't later than `moment`, in UTC."""
        # Two weeks back: a weekly time can be up to a week and a clock change ago.
        latest = self.next_after(moment - timedelta(days=0 if self.every is Every.HOURLY else 15, hours=3), local)
        while (following := self.next_after(latest, local)) <= moment:
            latest = following
        return latest

    def _hourly(self, moment: datetime, local: ToLocal) -> Iterator[datetime]:
        assert self.minute is not None  # noqa: S101 - _fits checked it
        current = moment.replace(second=0, microsecond=0)
        while True:
            # Twice, for zones whose clocks change by half an hour: the first step may land after such a change.
            for _ in range(2):
                current += timedelta(minutes=(self.minute - local(current).minute) % HOUR_MINUTES)
            yield current
            current += timedelta(minutes=1)

    def _on_days(self, moment: datetime, local: ToLocal) -> Iterator[datetime]:
        assert self.at is not None  # noqa: S101 - _fits checked it
        at = time.fromisoformat(self.at)
        day = local(moment).date() - timedelta(days=1)  # a time moved by a clock change can end up on the next date
        while True:
            if self.every is Every.DAILY or WEEK[day.weekday()] in self.days:
                yield moment_of(day, at, local)
            day += timedelta(days=1)


def moment_of(day: date, at: time, local: ToLocal) -> datetime:
    """The one moment, in UTC, that stands for the local time `at` on `day`."""
    wall = datetime.combine(day, at, UTC)  # the wall clock's digits; not UTC, only a base to subtract offsets from
    offsets = [_offset(local, wall + timedelta(days=days)) for days in (-1, 1)]  # before and after a clock change
    readings = sorted(wall - offset for offset in offsets)
    exact = [moment for moment in readings if local(moment).replace(tzinfo=UTC) == wall]
    if exact:
        return exact[0]  # the first, when it happens twice
    return wall - offsets[0]  # skipped: with the offset before the change, it's as much later as the clocks moved


def _offset(local: ToLocal, moment: datetime) -> timedelta:
    offset = local(moment).utcoffset()
    assert offset is not None  # noqa: S101 - Clock.local always has one
    return offset
