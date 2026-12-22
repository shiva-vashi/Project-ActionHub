"""Time, behind a protocol so tests can control it. Stored times are UTC ISO strings that sort as text."""

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, timezone-aware."""

    def local(self, moment: datetime) -> datetime:
        """The same moment as this machine's local time, with its UTC offset then."""


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def local(self, moment: datetime) -> datetime:
        return moment.astimezone()  # the system's own rules, so no time zone data is needed


def to_iso(moment: datetime) -> str:
    """`2026-12-12T10:00:00.000+00:00`: always UTC with milliseconds, so stored times compare as text."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")
