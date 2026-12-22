"""Tests for the schedules through tasks, as every interface and the worker use them, on a clock moved by hand."""

import json
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from helpers.app import make_app
from helpers.clock import NEW_YORK, FakeClock, zone
from helpers.engine import claim
from helpers.repos import onboard_tool_repo, tool_manifest, write_repo
from project_action_hub import tasks
from project_action_hub.core.db import connect
from project_action_hub.core.exceptions import (
    InvalidRequestError,
    RepoNotFoundError,
    ScheduleNotFoundError,
    StorageUnavailableError,
    UnknownTaskError,
)
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import RunRecord, RunStatus
from project_action_hub.ops.schedules import CATCH_UP, ScheduleQueuer
from project_action_hub.tasks import SkipKind, Timing
from project_action_hub.tasks.app import internals
from project_action_hub.tasks.scheduling import build_schedule_queuer

CTX = LogContext.start("trk-schedules")
DAILY = Timing(every="daily", at="06:00")
HOURLY = Timing(every="hourly", minute=0)
START = datetime(2027, 1, 5, 5, 0, tzinfo=UTC)  # an hour before DAILY is due
DUE = START + timedelta(hours=1)
SECOND = timedelta(seconds=1)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(START)


@pytest.fixture
def app(tmp_path: Path, clock: FakeClock) -> tasks.App:
    """An app with the tool repository onboarded."""
    onboard_tool_repo(tmp_path)
    return make_app(tmp_path, clock=clock)


def add(app: tasks.App, timing: Timing = DAILY, **options: Any) -> int:
    inputs = options.pop("inputs", {"count": 1})
    state = tasks.create_schedule(app, "Tool-Repo", "make", inputs, timing=timing, ctx=CTX, **options)
    return state.schedule.schedule_id


def queuer(app: tasks.App) -> ScheduleQueuer:
    return build_schedule_queuer(app, CTX)


def queue_at(app: tasks.App, clock: FakeClock, moment: datetime) -> list[RunRecord]:
    """Let a worker's pass happen at `moment`; every queued run then."""
    clock.current = moment
    queuer(app).queue_due()
    return app.queue.queued()


def next_run(app: tasks.App, schedule_id: int) -> datetime | None:
    moment = tasks.get_schedule(app, schedule_id).schedule.next_run_at
    return None if moment is None else datetime.fromisoformat(moment)


def finish(app: tasks.App, run: RunRecord) -> None:
    claim(internals(app).engine, run)
    internals(app).engine.store.finish(run.run_id, RunStatus.SUCCEEDED, exit_code=0)


def change_manifest(tmp_path: Path, **make_fields: object) -> None:
    document = tool_manifest()
    document["tasks"][0].update(make_fields)
    write_repo(tmp_path / "repos" / "Tool-Repo", document)


def test_current_time_is_the_clocks_moment_in_local_time(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock(datetime(2026, 12, 12, 10, tzinfo=UTC), NEW_YORK)

    # Act
    now = tasks.current_time(make_app(tmp_path, clock=clock))

    # Assert
    assert now.isoformat() == "2026-12-12T05:00:00-05:00"


# Queueing what's due


def test_due_schedule_queues_one_run_like_any_other(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    schedule_id = add(app, inputs={"count": 3}, dry_run=True)

    # Act
    early = queue_at(app, clock, DUE - SECOND)
    runs = queue_at(app, clock, DUE + SECOND)
    again = queue_at(app, clock, DUE + 2 * SECOND)

    # Assert
    assert (early, len(runs), again) == ([], 1, runs)
    [run] = runs
    assert run.params == {"repo": "Tool-Repo", "task": "make", "inputs": {"count": 3}}
    assert (run.dry_run, run.lock_key, run.max_attempts) == (True, "repo:Tool-Repo", 3)
    assert (run.source, tasks.schedule_of(run)) == (f"schedule:{schedule_id}", schedule_id)
    schedule = tasks.get_schedule(app, schedule_id).schedule
    assert schedule.last_run == run
    assert next_run(app, schedule_id) == DUE + timedelta(days=1)


def test_schedule_runs_once_a_day_over_both_clock_changes(tmp_path: Path) -> None:
    # Arrange: 01:30 happens twice on 7 November, and 02:30 doesn't exist on 14 March
    onboard_tool_repo(tmp_path)

    for first_day, at in ((datetime(2027, 3, 13, tzinfo=UTC), "02:30"), (datetime(2027, 11, 6, tzinfo=UTC), "01:30")):
        clock = FakeClock(first_day + timedelta(hours=12), NEW_YORK)
        app = make_app(tmp_path, clock=clock)
        schedule_id = add(app, Timing(every="daily", at=at))
        dates = []

        # Act: a worker looks every 10 minutes for three days
        for _ in range(3 * 24 * 6):
            clock.advance(600)
            queuer(app).queue_due()
            for run in app.queue.queued():
                dates.append(clock.local(clock.now()).date())
                finish(app, run)

        # Assert
        assert len(dates) == len(set(dates)) == 3
        tasks.delete_schedule(app, schedule_id, ctx=CTX)


def test_two_workers_queue_each_due_time_once(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    ids = [add(app, HOURLY) for _ in range(8)]
    clock.current = DUE + SECOND
    workers = [queuer(app) for _ in range(4)]
    barrier = threading.Barrier(len(workers))

    def work(worker: ScheduleQueuer) -> None:
        barrier.wait()
        worker.queue_due()

    threads = [threading.Thread(target=work, args=(worker,)) for worker in workers]

    # Act
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # Assert
    assert sorted(tasks.schedule_of(run) or 0 for run in app.queue.queued()) == ids
    assert all(tasks.get_schedule(app, i).schedule.skipped is None for i in ids)


def test_worker_that_read_the_due_time_before_another_took_it_queues_nothing(app: tasks.App, clock: FakeClock) -> None:
    # Arrange: this worker sees the schedule as due, then another one queues its run
    schedule_id = add(app)
    clock.current = DUE + SECOND
    late = queuer(app)
    seen = late.store.due()
    queuer(app).queue_due()

    # Act
    late.store.due = lambda: seen  # type: ignore[method-assign]
    late.queue_due()

    # Assert
    assert len(app.queue.queued()) == 1
    assert tasks.get_schedule(app, schedule_id).schedule.skipped is None


@pytest.mark.parametrize("change", ["pause", "edit", "delete"])
def test_schedule_changed_while_a_worker_queues_it_queues_nothing(
    app: tasks.App, clock: FakeClock, change: str
) -> None:
    # Arrange: the worker read the schedule as due just before the change
    schedule_id = add(app)
    clock.current = DUE + SECOND
    worker = queuer(app)
    seen = worker.store.due()
    if change == "pause":
        tasks.change_schedule(app, schedule_id, ctx=CTX, enabled=False)
    elif change == "edit":
        tasks.change_schedule(app, schedule_id, ctx=CTX, inputs={"count": 9})
    else:
        tasks.delete_schedule(app, schedule_id, ctx=CTX)

    # Act
    worker.store.due = lambda: seen  # type: ignore[method-assign]
    worker.queue_due()

    # Assert
    assert app.queue.queued() == []


@pytest.mark.parametrize("where", ["before the claim", "after the claim"])
def test_failure_while_queueing_neither_loses_nor_doubles_the_run(
    app: tasks.App, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    # Arrange: the database fails inside the transaction that claims the time and stores the run
    schedule_id = add(app)
    clock.current = DUE + SECOND
    worker = queuer(app)
    claim_due = worker.store.claim

    def failing(*args: Any) -> None:
        if where == "after the claim":
            claim_due(*args)
        raise StorageUnavailableError("disk I/O error")

    # Act
    with monkeypatch.context() as patch:
        patch.setattr(worker.store, "claim", failing)
        worker.queue_due()
    after_failure = app.queue.queued(), next_run(app, schedule_id)
    queuer(app).queue_due()

    # Assert
    assert after_failure == ([], DUE)
    assert len(app.queue.queued()) == 1
    assert tasks.get_schedule(app, schedule_id).schedule.skipped is None


# Skipping


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.RUNNING])
def test_previous_run_unfinished_skips_and_records_it(app: tasks.App, clock: FakeClock, status: RunStatus) -> None:
    # Arrange
    schedule_id = add(app)
    [first] = queue_at(app, clock, DUE)
    if status is RunStatus.RUNNING:
        claim(internals(app).engine, first)

    # Act
    queue_at(app, clock, DUE + timedelta(days=1, seconds=1))

    # Assert
    assert [run.run_id for run in app.queue.history()] == [first.run_id]
    schedule = tasks.get_schedule(app, schedule_id).schedule
    assert schedule.skipped is not None
    assert schedule.skipped.kind is SkipKind.PREVIOUS_RUN
    assert datetime.fromisoformat(schedule.skipped.at) == DUE + timedelta(days=1)
    assert schedule.skipped.reason == f"its previous run, {first.run_id}, was still {status}"
    assert schedule.skipped_since_last_run
    assert next_run(app, schedule_id) == DUE + timedelta(days=2)


def test_finished_previous_run_lets_the_next_one_queue(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    schedule_id = add(app)
    [first] = queue_at(app, clock, DUE)
    queue_at(app, clock, DUE + timedelta(days=1))
    finish(app, first)

    # Act
    [second] = queue_at(app, clock, DUE + timedelta(days=2))

    # Assert
    schedule = tasks.get_schedule(app, schedule_id).schedule
    assert schedule.last_run_id == second.run_id != first.run_id
    assert not schedule.skipped_since_last_run


def test_other_schedules_run_of_the_same_task_doesnt_skip_this_one(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    add(app)
    add(app, Timing(every="daily", at="06:30"))
    queue_at(app, clock, DUE)

    # Act / Assert
    assert len(queue_at(app, clock, DUE + timedelta(minutes=30))) == 2


# Missed times


@pytest.mark.parametrize(
    ("timing", "late", "queued"),
    [
        pytest.param(DAILY, CATCH_UP, 1, id="within-the-limit"),
        pytest.param(DAILY, CATCH_UP + SECOND, 0, id="past-the-limit"),
        pytest.param(DAILY, timedelta(days=10, minutes=5), 1, id="days-missed-but-the-latest-is-recent"),
        pytest.param(DAILY, timedelta(days=10, hours=5), 0, id="days-missed"),
        pytest.param(HOURLY, timedelta(hours=50, minutes=59), 1, id="many-hours-missed"),
    ],
)
def test_missed_times_run_at_most_once(
    app: tasks.App, clock: FakeClock, timing: Timing, late: timedelta, queued: int
) -> None:
    # Arrange
    schedule_id = add(app, timing)

    # Act: the first worker starts late, and goes on looking
    now = DUE + late
    for seconds in range(3):
        runs = queue_at(app, clock, now + timedelta(seconds=seconds))

    # Assert
    assert len(runs) == queued
    skipped = tasks.get_schedule(app, schedule_id).schedule.skipped
    assert (None if skipped is None else skipped.kind) == (None if queued else SkipKind.MISSED)
    following = next_run(app, schedule_id)
    assert following is not None
    assert following > now


def test_missed_time_is_recorded_as_the_latest_one(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    schedule_id = add(app)

    # Act
    queue_at(app, clock, DUE + timedelta(days=3, hours=2))

    # Assert
    skipped = tasks.get_schedule(app, schedule_id).schedule.skipped
    assert skipped is not None
    assert datetime.fromisoformat(skipped.at) == DUE + timedelta(days=3)
    assert skipped.reason == "no worker could queue it within 1 hour of that time"


@pytest.mark.parametrize("hours", [-5, 5])
def test_time_zone_changed_since_the_time_was_stored_goes_by_the_new_zone(
    app: tasks.App, clock: FakeClock, hours: int
) -> None:
    # Arrange: stored as 06:00 UTC
    schedule_id = add(app)
    clock.to_local = zone(hours)

    # Act: a worker looks every 10 minutes for two days
    local_times = []
    for _ in range(2 * 24 * 6):
        clock.advance(600)
        queuer(app).queue_due()
        for run in app.queue.queued():
            local_times.append(f"{clock.local(clock.now()):%H:%M}")
            finish(app, run)

    # Assert
    assert set(local_times) == {"06:00"}
    skipped = tasks.get_schedule(app, schedule_id).schedule.skipped
    assert skipped is None or skipped.kind is SkipKind.MISSED


# Pausing and changing


def test_pause_and_resume_never_catch_up(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    schedule_id = add(app)
    paused = tasks.change_schedule(app, schedule_id, ctx=CTX, enabled=False).schedule

    # Act: resumed a minute after a time that passed while it was paused
    while_paused = queue_at(app, clock, DUE)
    clock.current = DUE + timedelta(minutes=1)
    tasks.change_schedule(app, schedule_id, ctx=CTX, enabled=True)
    after_resume = queue_at(app, clock, DUE + timedelta(minutes=2))

    # Assert
    assert (paused.enabled, paused.next_run_at) == (False, None)
    assert (while_paused, after_resume) == ([], [])
    assert next_run(app, schedule_id) == DUE + timedelta(days=1)
    assert len(queue_at(app, clock, DUE + timedelta(days=1))) == 1


def test_resume_of_a_schedule_thats_on_keeps_a_due_time(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    schedule_id = add(app)
    clock.current = DUE + SECOND

    # Act
    tasks.change_schedule(app, schedule_id, ctx=CTX, enabled=True)

    # Assert
    assert next_run(app, schedule_id) == DUE


@pytest.mark.parametrize("at", ["05:50", "06:00", "06:10"])
def test_edited_time_never_runs_at_once(app: tasks.App, clock: FakeClock, at: str) -> None:
    # Arrange: 06:00 is due and no worker has queued it yet
    schedule_id = add(app)
    clock.current = DUE + timedelta(minutes=5)

    # Act
    tasks.change_schedule(app, schedule_id, ctx=CTX, timing=Timing(every="daily", at=at))
    queuer(app).queue_due()

    # Assert
    following = next_run(app, schedule_id)
    assert app.queue.queued() == []
    assert following is not None
    assert (following > clock.now(), f"{following:%H:%M}") == (True, at)


def test_edit_of_a_paused_schedule_leaves_it_paused(app: tasks.App) -> None:
    # Arrange
    schedule_id = add(app, enabled=False)

    # Act
    changed = tasks.change_schedule(app, schedule_id, ctx=CTX, timing=HOURLY, inputs={"count": 2}, dry_run=True)

    # Assert
    schedule = changed.schedule
    assert (schedule.enabled, schedule.timing, schedule.inputs, schedule.dry_run) == (False, HOURLY, {"count": 2}, True)


def test_new_schedule_doesnt_run_at_once(app: tasks.App, clock: FakeClock) -> None:
    # Arrange: created in the very second it would be due
    clock.current = DUE
    schedule_id = add(app)

    # Act / Assert
    assert queue_at(app, clock, DUE + SECOND) == []
    assert next_run(app, schedule_id) == DUE + timedelta(days=1)


# Checks


@pytest.mark.parametrize(
    ("repo", "task", "inputs", "dry_run", "error"),
    [
        ("Nope", "make", {}, False, RepoNotFoundError),
        ("Tool-Repo", "nope", {}, False, UnknownTaskError),
        ("Tool-Repo", "make", {}, False, InvalidRequestError),
        ("Tool-Repo", "make", {"count": "x"}, False, InvalidRequestError),
        ("Tool-Repo", "hello", {}, True, InvalidRequestError),
    ],
)
def test_create_refuses_what_queueing_would(  # noqa: PLR0913, PLR0917 - one per case value
    app: tasks.App, repo: str, task: str, inputs: dict[str, Any], dry_run: bool, error: type[Exception]
) -> None:
    with pytest.raises(error):
        tasks.create_schedule(app, repo, task, inputs, timing=DAILY, ctx=CTX, dry_run=dry_run)
    assert tasks.schedules(app) == []


def test_change_refuses_bad_inputs_and_changes_nothing(app: tasks.App) -> None:
    # Arrange
    schedule_id = add(app)

    # Act
    with pytest.raises(InvalidRequestError, match="Invalid inputs for Tool-Repo make"):
        tasks.change_schedule(app, schedule_id, ctx=CTX, inputs={"count": -1}, timing=HOURLY)

    # Assert
    schedule = tasks.get_schedule(app, schedule_id).schedule
    assert (schedule.inputs, schedule.timing) == ({"count": 1}, DAILY)


@pytest.mark.parametrize("schedule_id", [0, -1, 99, 2**70])
def test_unknown_schedule_raises(app: tasks.App, schedule_id: int) -> None:
    with pytest.raises(ScheduleNotFoundError):
        tasks.get_schedule(app, schedule_id)
    with pytest.raises(ScheduleNotFoundError):
        tasks.change_schedule(app, schedule_id, ctx=CTX, enabled=False)
    with pytest.raises(ScheduleNotFoundError):
        tasks.delete_schedule(app, schedule_id, ctx=CTX)


def test_deleted_schedules_id_isnt_used_again(app: tasks.App) -> None:
    # Arrange
    first = add(app)
    tasks.delete_schedule(app, first, ctx=CTX)

    # Act / Assert
    assert add(app) != first


# Schedules that can't run any more


def test_invalid_schedule_queues_nothing_and_leaves_the_others_alone(
    app: tasks.App, clock: FakeClock, tmp_path: Path
) -> None:
    # Arrange: the manifest changes after the worker started, so one schedule's inputs don't fit any more
    worker = queuer(app)
    broken, valid = add(app, inputs={"count": 1}), add(app, inputs={"count": 7})
    clock.current = START + timedelta(minutes=1)
    worker.queue_due()
    inputs = tool_manifest()["tasks"][0]["inputs"]
    inputs["properties"]["count"]["minimum"] = 5
    change_manifest(tmp_path, inputs=inputs)

    # Act
    clock.current = DUE + SECOND
    worker.queue_due()

    # Assert
    assert [tasks.schedule_of(run) for run in app.queue.queued()] == [valid]
    app.repos.reload()
    state = tasks.get_schedule(app, broken)
    assert "count: 1 is less than the minimum of 5" in state.problem
    assert state.schedule.skipped is not None
    assert state.schedule.skipped.kind is SkipKind.INVALID
    assert state.schedule.skipped.reason == state.problem
    assert next_run(app, broken) == DUE + timedelta(days=1)
    assert tasks.get_schedule(app, valid).problem == ""


@pytest.mark.parametrize("gone", ["repository", "task", "manifest"])
def test_schedule_of_something_gone_can_still_be_paused_and_deleted(
    app: tasks.App, clock: FakeClock, tmp_path: Path, gone: str
) -> None:
    # Arrange
    schedule_id = add(app)
    if gone == "repository":
        (tmp_path / "contract" / "repos.json").write_text('{"schema_version": "1", "repos": []}', encoding="utf-8")
    elif gone == "task":
        change_manifest(tmp_path, name="make-more")
    else:
        write_repo(tmp_path / "repos" / "Tool-Repo", "{broken")
    app.repos.reload()

    # Act
    runs = queue_at(app, clock, DUE)
    paused = tasks.change_schedule(app, schedule_id, ctx=CTX, enabled=False)
    tasks.delete_schedule(app, schedule_id, ctx=CTX)

    # Assert
    assert runs == []
    assert paused.problem
    assert paused.schedule.skipped is not None
    assert paused.schedule.skipped.kind is SkipKind.INVALID
    assert tasks.schedules(app) == []


def test_bug_in_one_schedules_checks_doesnt_stop_the_others(
    app: tasks.App, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    bad, good = add(app), add(app)
    clock.current = DUE
    worker = queuer(app)
    queue = worker.queue

    def buggy(schedule: Any, *args: Any) -> RunRecord:
        if schedule.schedule_id == bad:
            raise RuntimeError("bug")
        return queue(schedule, *args)

    monkeypatch.setattr(worker, "queue", buggy)

    # Act
    worker.queue_due()

    # Assert
    assert [tasks.schedule_of(run) for run in app.queue.queued()] == [good]
    skipped = tasks.get_schedule(app, bad).schedule.skipped
    assert skipped is not None
    assert (skipped.kind, skipped.reason) == (SkipKind.INVALID, "bug")


def test_unreadable_repositories_keep_the_run_due_until_its_too_late(
    app: tasks.App, clock: FakeClock, tmp_path: Path
) -> None:
    # Arrange
    schedule_id = add(app)
    repos_file = tmp_path / "contract" / "repos.json"
    good = repos_file.read_text(encoding="utf-8")
    repos_file.write_text("{", encoding="utf-8")
    worker = queuer(app)

    # Act
    clock.current = DUE
    worker.queue_due()
    while_broken = app.queue.queued(), next_run(app, schedule_id)
    repos_file.write_text(good, encoding="utf-8")
    clock.advance(1)
    worker.queue_due()
    too_soon = app.queue.queued()
    clock.advance(30)
    worker.queue_due()

    # Assert
    assert while_broken == ([], DUE)
    assert too_soon == []
    assert len(app.queue.queued()) == 1


# Housekeeping


def test_schedule_outlives_its_deleted_run(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    schedule_id = add(app)
    [run] = queue_at(app, clock, DUE)
    finish(app, run)
    clock.advance(31 * 86400)

    # Act
    removed = internals(app).engine.store.prune(older_than_days=30)

    # Assert
    schedule = tasks.get_schedule(app, schedule_id).schedule
    assert removed == 1
    assert (schedule.last_run_id, schedule.last_run) == (run.run_id, None)
    assert len(queue_at(app, clock, DUE + timedelta(days=40))) == 1


# The worker's loop


def test_tick_queues_in_the_background_and_stop_ends_it(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    add(app)
    worker = queuer(app)
    worker.tick()
    before = app.queue.queued()
    clock.current = DUE

    # Act
    worker.tick()
    deadline = time.monotonic() + 10
    while not app.queue.queued() and time.monotonic() < deadline:
        time.sleep(0.01)
    worker.stop(10)
    clock.advance(86400)
    worker.tick()

    # Assert
    assert before == []
    assert len(app.queue.queued()) == 1
    assert app.queue.queued()[0].source.startswith("schedule:")


def test_tick_never_raises(app: tasks.App, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    add(app)
    clock.current = DUE
    worker = queuer(app)

    def locked() -> bool:
        raise StorageUnavailableError("database is locked")

    def broken() -> list[Any]:
        raise RuntimeError("bug")

    # Act: a database failure on the loop's thread, then a bug in the background
    with monkeypatch.context() as patch:
        patch.setattr(worker.store, "any_due", locked)
        worker.tick()
    with monkeypatch.context() as patch:
        patch.setattr(worker.store, "due", broken)
        worker.tick()
        worker.stop(10)

    # Assert
    assert app.queue.queued() == []


def test_existing_database_gets_the_table_and_no_schedules(app: tasks.App, tmp_path: Path) -> None:
    # Arrange: a database from before schedules
    path = internals(app).engine.store.path
    with closing(connect(path)) as conn:
        conn.execute("DROP TABLE schedules")
        conn.execute("DELETE FROM schema_migrations WHERE source = 'schedules'")

    # Act
    again = make_app(tmp_path)

    # Assert
    assert tasks.schedules(again) == []


def test_as_dict_is_json_ready(app: tasks.App, clock: FakeClock) -> None:
    # Arrange
    schedule_id = add(app)
    queue_at(app, clock, DUE)

    # Act
    values = json.loads(json.dumps(tasks.get_schedule(app, schedule_id).as_dict()))

    # Assert
    assert values["timing"] == {"every": "daily", "minute": None, "at": "06:00", "days": []}
    assert (values["when"], values["enabled"], values["problem"]) == ("daily at 06:00", True, "")
    assert values["last_run"]["status"] == "queued"
