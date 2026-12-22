"""Schedules with real processes: a worker killed while it queues a due run, and one that queues and starts it."""

import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from helpers.app import make_app
from helpers.clock import FakeClock
from helpers.repos import onboard_tool_repo
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import RunStatus
from project_action_hub.tasks.scheduling import build_schedule_queuer

pytestmark = pytest.mark.integration

CTX = LogContext.start("trk-schedules")
KILLED = 9
TIMEOUT = 30.0
START = datetime(2027, 1, 5, 5, 0, tzinfo=UTC)
DAILY = tasks.Timing(every="daily", at="06:00")

# Queues what's due an hour after START, and ends without any clean-up once the claim is written but not committed.
KILLED_WORKER = f"""
import os, sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from helpers.clock import FakeClock
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.tasks.scheduling import build_schedule_queuer

clock = FakeClock(datetime.fromisoformat("2027-01-05T06:00:01+00:00"))
app = tasks.open_app(config_dir=Path(sys.argv[2]), environ={{}}, configure_logs=False, clock=clock)
worker = build_schedule_queuer(app, LogContext.start())
claim = worker.store.claim

def killed(*args):
    claim(*args)
    os._exit({KILLED})

worker.store.claim = killed
worker.queue_due()
"""


def test_worker_killed_while_queueing_neither_loses_nor_doubles_the_run(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    clock = FakeClock(START)
    app = make_app(tmp_path, clock=clock)
    schedule = tasks.create_schedule(app, "Tool-Repo", "make", {"count": 1}, timing=DAILY, ctx=CTX).schedule
    tests_dir = Path(__file__).parents[1]

    # Act
    killed = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-c", KILLED_WORKER, str(tests_dir), str(app.config.config_dir)], timeout=TIMEOUT, check=False
    )
    after_kill = app.queue.queued(), tasks.get_schedule(app, schedule.schedule_id).schedule
    clock.advance(3602)
    for _ in range(2):
        build_schedule_queuer(app, CTX).queue_due()

    # Assert
    assert killed.returncode == KILLED
    assert after_kill == ([], schedule)
    assert len(app.queue.queued()) == 1


def test_two_workers_run_a_due_schedule_once(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    clock = FakeClock(START)
    app = make_app(tmp_path, clock=clock)
    schedule = tasks.create_schedule(app, "Tool-Repo", "make", {"count": 2}, timing=DAILY, ctx=CTX).schedule
    clock.current = START + timedelta(hours=1)
    stop = threading.Event()
    workers = [threading.Thread(target=tasks.run_worker, args=(app, stop), kwargs={"ctx": CTX}) for _ in range(2)]

    # Act
    for worker in workers:
        worker.start()
    try:
        deadline = time.monotonic() + TIMEOUT
        while not any(run.finished for run in app.queue.history()) and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        stop.set()
        for worker in workers:
            worker.join(TIMEOUT)

    # Assert
    [run] = app.queue.history()
    assert run.status is RunStatus.SUCCEEDED
    assert tasks.schedule_of(run) == schedule.schedule_id
