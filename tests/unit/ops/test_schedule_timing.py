"""Tests for when schedules are due: month ends, clock changes in both directions, and what a timing refuses."""

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
from pydantic import ValidationError

from helpers.clock import NEW_YORK, zone
from project_action_hub.ops.schedules import Timing, timing_fields
from project_action_hub.ops.schedules.timing import ToLocal

INDIA = zone(5.5)
# Lord Howe Island in 2027: the clocks change by half an hour.
LORD_HOWE = zone(11, (datetime(2027, 4, 3, 15, tzinfo=UTC), 10.5), (datetime(2027, 10, 2, 15, 30, tzinfo=UTC), 11))
# Clocks that go from 24:00 to 01:00, so 00:30 doesn't exist on 26 March.
MIDNIGHT_GAP = zone(2, (datetime(2027, 3, 25, 22, tzinfo=UTC), 3))
# Samoa skipped 30 December 2011 altogether.
SAMOA = zone(-10, (datetime(2011, 12, 30, 10, tzinfo=UTC), 14))

HOURLY = Timing(every="hourly", minute=15)
DAILY = Timing(every="daily", at="02:30")


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def due(timing: Timing, after: str, count: int, local: ToLocal) -> list[str]:
    """The next `count` due times after `after` (UTC), as local times with their offset."""
    moment, times = utc(after), []
    for _ in range(count):
        moment = timing.next_after(moment, local)
        times.append(local(moment).strftime("%a %m-%d %H:%M %z"))
    return times


@pytest.mark.parametrize(
    ("timing", "after", "local", "expected"),
    [
        pytest.param(
            DAILY, "2026-12-30 20:00", INDIA, ["Thu 12-31 02:30 +0530", "Fri 01-01 02:30 +0530"], id="year-end"
        ),
        pytest.param(DAILY, "2028-02-28 12:00", zone(0), ["Tue 02-29 02:30 +0000", "Wed 03-01 02:30 +0000"], id="leap"),
        pytest.param(
            Timing(every="weekly", days=("mon", "thu"), at="06:30"),
            "2027-01-28 12:00",
            zone(0),
            ["Mon 02-01 06:30 +0000", "Thu 02-04 06:30 +0000", "Mon 02-08 06:30 +0000"],
            id="weekly-over-a-month-end",
        ),
        pytest.param(
            HOURLY, "2027-01-31 22:30", zone(0), ["Sun 01-31 23:15 +0000", "Mon 02-01 00:15 +0000"], id="hourly"
        ),
        pytest.param(
            HOURLY, "2027-01-31 22:30", INDIA, ["Mon 02-01 04:15 +0530", "Mon 02-01 05:15 +0530"], id="half-hour"
        ),
    ],
)
def test_next_after_goes_over_month_ends(timing: Timing, after: str, local: ToLocal, expected: list[str]) -> None:
    assert due(timing, after, len(expected), local) == expected


def test_next_after_is_never_the_moment_itself() -> None:
    # Arrange: exactly a due time
    moment = utc("2027-01-05 02:30")

    # Act / Assert
    assert DAILY.next_after(moment, zone(0)) == moment + timedelta(days=1)
    assert DAILY.latest_at(moment, zone(0)) == moment


@pytest.mark.parametrize(
    ("timing", "after", "local", "expected"),
    [
        pytest.param(
            DAILY,
            "2027-03-13 12:00",
            NEW_YORK,
            ["Sun 03-14 03:30 -0400", "Mon 03-15 02:30 -0400"],
            id="skipped-time-runs-an-hour-later",
        ),
        pytest.param(
            Timing(every="daily", at="01:30"),
            "2027-11-06 12:00",
            NEW_YORK,
            ["Sun 11-07 01:30 -0400", "Mon 11-08 01:30 -0500"],
            id="repeated-time-runs-the-first-time",
        ),
        pytest.param(
            Timing(every="weekly", days=("sun",), at="02:30"),
            "2027-03-08 12:00",
            NEW_YORK,
            ["Sun 03-14 03:30 -0400", "Sun 03-21 02:30 -0400"],
            id="weekly-skipped-time",
        ),
        pytest.param(
            Timing(every="daily", at="06:30"),
            "2027-03-13 12:00",
            NEW_YORK,
            ["Sun 03-14 06:30 -0400", "Mon 03-15 06:30 -0400"],
            id="another-time-keeps-its-local-time",
        ),
        pytest.param(
            Timing(every="daily", at="00:30"),
            "2027-03-24 23:00",
            MIDNIGHT_GAP,
            ["Fri 03-26 01:30 +0300", "Sat 03-27 00:30 +0300"],
            id="skipped-after-midnight-stays-on-its-date",
        ),
        pytest.param(
            Timing(every="daily", at="06:00"),
            "2011-12-29 15:00",
            SAMOA,
            ["Thu 12-29 06:00 -1000", "Sat 12-31 06:00 +1400", "Sun 01-01 06:00 +1400"],
            id="skipped-date",
        ),
    ],
)
def test_clock_change_gives_one_run_a_day(timing: Timing, after: str, local: ToLocal, expected: list[str]) -> None:
    assert due(timing, after, len(expected), local) == expected


@pytest.mark.parametrize("after", ["2027-03-14 04:20", "2027-11-07 03:20"])
def test_hourly_goes_by_real_hours_over_a_clock_change(after: str) -> None:
    # Act
    moments = [utc(after)]
    for _ in range(6):
        moments.append(HOURLY.next_after(moments[-1], NEW_YORK))

    # Assert
    assert {later - earlier for earlier, later in pairwise(moments[1:])} == {timedelta(hours=1)}


@pytest.mark.parametrize("after", ["2027-04-03 12:00", "2027-10-02 12:00"])
def test_hourly_keeps_its_minute_when_the_clocks_change_by_half_an_hour(after: str) -> None:
    times = due(HOURLY, after, 8, LORD_HOWE)

    assert len(set(times)) == 8
    assert all(":15 " in time for time in times)


@pytest.mark.parametrize("local", [NEW_YORK, LORD_HOWE, INDIA])
@pytest.mark.parametrize("day", ["2027-03-14", "2027-04-04", "2027-10-03", "2027-11-07", "2027-06-01"])
@pytest.mark.parametrize("timing", [HOURLY, DAILY, Timing(every="weekly", days=("sun",), at="01:30")])
def test_latest_and_next_agree_at_every_moment(timing: Timing, day: str, local: ToLocal) -> None:
    # Arrange
    start = utc(f"{day} 00:07") - timedelta(days=1)

    for minutes in range(0, 3 * 24 * 60, 29):
        moment = start + timedelta(minutes=minutes)

        # Act
        latest, following = timing.latest_at(moment, local), timing.next_after(moment, local)

        # Assert: they're neighbours, on each side of the moment
        assert latest <= moment < following
        assert timing.next_after(latest, local) == following


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"every": "daily"}, "daily needs at"),
        ({"every": "daily", "at": "06:00", "minute": 5}, "daily takes no minute"),
        ({"every": "weekly", "at": "06:00"}, "weekly needs days"),
        ({"every": "weekly", "days": ["mon"]}, "weekly needs at"),
        ({"every": "hourly"}, "hourly needs minute"),
        ({"every": "hourly", "minute": 60}, "less than or equal to 59"),
        ({"every": "daily", "at": "24:00"}, "should match pattern"),
        ({"every": "daily", "at": "6:00"}, "should match pattern"),
        ({"every": "weekly", "at": "06:00", "days": ["someday"]}, "should be 'mon'"),
        ({"every": "yearly"}, "'hourly', 'daily' or 'weekly'"),
        ({"every": "daily", "at": "06:00", "cron": "* * * * *"}, "Extra inputs are not permitted"),
    ],
)
def test_timing_refuses_what_doesnt_fit(values: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValidationError, match=problem.replace("*", r"\*")):
        Timing.model_validate(values)


def test_describe_and_days_in_week_order() -> None:
    weekly = Timing.model_validate({"every": "weekly", "days": ["sun", "mon", "sun"], "at": "06:30"})

    assert weekly.describe() == "weekly on Mon, Sun at 06:30"
    assert DAILY.describe() == "daily at 02:30"
    assert Timing(every="hourly", minute=5).describe() == "hourly at minute 05"


def test_system_clock_follows_the_systems_clock_changes() -> None:
    # Arrange: POSIX reads the rules in TZ, whatever time zone data is installed; Windows skips them for the US ones
    script = (
        "from datetime import UTC, datetime\n"
        "from project_action_hub.core.clock import SystemClock\n"
        "from project_action_hub.ops.schedules import Timing\n"
        "local, moment = SystemClock().local, datetime(2027, 3, 13, 20, tzinfo=UTC)\n"
        "for _ in range(2):\n"
        "    moment = Timing(every='daily', at='02:30').next_after(moment, local)\n"
        "    print(local(moment).isoformat())\n"
    )

    # Act
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-c", script],
        env={**os.environ, "TZ": "PST8PDT,M3.2.0,M11.1.0"},
        capture_output=True,
        text=True,
        check=True,
    )

    # Assert
    assert done.stdout.split() == ["2027-03-14T03:30:00-07:00", "2027-03-15T02:30:00-07:00"]


@pytest.mark.parametrize(
    ("every", "fields"),
    [("hourly", ("minute",)), ("daily", ("at",)), ("weekly", ("at", "days")), ("yearly", ()), ("", ())],
)
def test_timing_fields_names_what_each_kind_takes(every: str, fields: tuple[str, ...]) -> None:
    assert timing_fields(every) == fields
