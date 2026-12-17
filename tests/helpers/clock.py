"""A clock tests move by hand."""

from datetime import UTC, datetime, timedelta


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 12, 10, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def seconds(self) -> float:
        """The current time as a monotonic-style number of seconds."""
        return self.current.timestamp()

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)
