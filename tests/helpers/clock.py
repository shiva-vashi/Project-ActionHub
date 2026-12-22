"""A clock tests move by hand, in a time zone of their choice."""

from datetime import UTC, datetime, timedelta, timezone

from project_action_hub.ops.schedules.timing import ToLocal


def zone(offset_hours: float, *changes: tuple[datetime, float]) -> ToLocal:
    """A time zone: `offset_hours` from UTC until the first change, then each change's offset from its moment on."""

    def local(moment: datetime) -> datetime:
        hours = [offset_hours, *(offset for start, offset in changes if start <= moment)][-1]
        return moment.astimezone(timezone(timedelta(hours=hours)))

    return local


# New York in 2027: 02:00 becomes 03:00 on 14 March, and 02:00 becomes 01:00 on 7 November.
NEW_YORK = zone(-5, (datetime(2027, 3, 14, 7, tzinfo=UTC), -4), (datetime(2027, 11, 7, 6, tzinfo=UTC), -5))


class FakeClock:
    def __init__(self, start: datetime | None = None, local: ToLocal | None = None) -> None:
        self.current = start or datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
        self.to_local = local or zone(0)

    def now(self) -> datetime:
        return self.current

    def local(self, moment: datetime) -> datetime:
        return self.to_local(moment)

    def seconds(self) -> float:
        """The current time as a monotonic-style number of seconds."""
        return self.current.timestamp()

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)
