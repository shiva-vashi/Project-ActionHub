"""Tests for RunStore: queue order, claiming, cancelling, finishing, retries, steps and pruning."""

import threading
from contextlib import closing
from pathlib import Path

import pytest

from helpers.clock import FakeClock
from helpers.engine import claim, make_engine, submit
from project_action_hub.core.db import CORE_MIGRATIONS, MigrationSource, apply_migrations, connect
from project_action_hub.core.exceptions import InvalidRunStateError, RunNotFoundError
from project_action_hub.core.tasking import Engine, RunStatus, StepStatus
from project_action_hub.core.tasking.schema import Schema
from project_action_hub.core.tasking.store import RunStore


def test_enqueue_stores_a_queued_run_with_its_request(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)

    # Act
    run = submit(engine, "echo", {"text": "hi"}, priority=5, source="console")

    # Assert
    assert run.run_id.startswith("run-")
    assert (run.status, run.task, run.priority, run.source) == (RunStatus.QUEUED, "echo", 5, "console")
    assert run.params == {"text": "hi", "times": 1}
    assert (run.tracking_id, run.attempt, run.max_attempts) == ("trk-test", 0, 3)
    assert run.created_at == "2026-12-12T10:00:00.000+00:00"
    assert not run.finished


def test_get_unknown_run_raises_run_not_found(tmp_path: Path) -> None:
    with pytest.raises(RunNotFoundError):
        make_engine(tmp_path).store.get("run-missing")


def test_queue_orders_by_priority_then_age(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    low = submit(engine, "echo", {"text": "a"}, priority=0)
    clock.advance(1)
    high = submit(engine, "echo", {"text": "b"}, priority=9)
    clock.advance(1)
    low_later = submit(engine, "echo", {"text": "c"}, priority=0)

    # Act
    order = [run.run_id for run in engine.store.queue()]

    # Assert
    assert order == [high.run_id, low.run_id, low_later.run_id]
    assert engine.store.next_ready() == engine.store.get(high.run_id)


def test_list_runs_filters_by_status_and_task_newest_first(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    first = submit(engine, "echo", {"text": "a"})
    clock.advance(1)
    second = submit(engine, "fail")
    engine.store.request_cancel(second.run_id)

    # Act / Assert
    assert [r.run_id for r in engine.store.list_runs()] == [second.run_id, first.run_id]
    assert [r.run_id for r in engine.store.list_runs(statuses=[RunStatus.CANCELLED])] == [second.run_id]
    assert [r.run_id for r in engine.store.list_runs(task="echo", limit=1)] == [first.run_id]
    assert engine.store.stored([first.run_id, "run-gone"]) == {first.run_id}


def test_claim_marks_running_once_and_counts_the_attempt(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = submit(engine, "echo", {"text": "a"})

    # Act
    claimed = engine.store.claim(run.run_id, worker_id="w1", host="h")
    again = engine.store.claim(run.run_id, worker_id="w2", host="h")

    # Assert
    assert claimed is not None
    assert (claimed.status, claimed.attempt, claimed.worker_id) == (RunStatus.RUNNING, 1, "w1")
    assert again is None
    assert engine.store.next_ready() is None
    assert [r.run_id for r in engine.store.running()] == [run.run_id]


# Lock keys


def submit_keyed(engine: Engine, key: str = "repo:a", *, priority: int = 0) -> str:
    return submit(engine, "echo", {"text": key}, lock_key=key, priority=priority).run_id


def next_id(engine: Engine) -> str | None:
    run = engine.store.next_ready()
    return run.run_id if run else None


def test_next_ready_skips_runs_whose_lock_key_a_running_run_holds(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    holder = submit_keyed(engine)
    blocked = submit_keyed(engine, priority=9)
    other_key = submit_keyed(engine, "repo:b", priority=5)
    no_key = submit_keyed(engine, "")
    engine.store.claim(holder, worker_id="w1", host="h")

    # Act
    started = []
    while (run_id := next_id(engine)) is not None:
        started.append(run_id)
        engine.store.claim(run_id, worker_id="w1", host="h")

    # Assert: the blocked run was passed, and can't be claimed by its ID either
    assert started == [other_key, no_key]
    assert engine.store.claim(blocked, worker_id="w2", host="h") is None
    assert engine.store.get(blocked).status is RunStatus.QUEUED


def test_runs_of_one_lock_key_start_by_priority_then_age(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    runs = [submit_keyed(engine, priority=priority) for priority in (0, 0, 5)]

    # Act
    started = []
    while (run_id := next_id(engine)) is not None:
        started.append(run_id)
        engine.store.claim(run_id, worker_id="w1", host="h")
        engine.store.finish(run_id, RunStatus.SUCCEEDED)

    # Assert
    assert started == [runs[2], runs[0], runs[1]]


@pytest.mark.parametrize("end", ["finish", "requeue", "release_claim"])
def test_a_lock_key_is_free_once_its_run_stops_running(tmp_path: Path, end: str) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    holder, waiting = submit_keyed(engine), submit_keyed(engine)
    engine.store.claim(holder, worker_id="w1", host="h")

    # Act
    if end == "finish":
        engine.store.finish(holder, RunStatus.FAILED)
    elif end == "requeue":
        engine.store.requeue(holder, delay_seconds=30, error_code="timeout", error_message="slow")
    else:
        engine.store.release_claim(holder)

    # Assert: another run can take the key, which the first one still needs if it runs again
    assert engine.store.claim(waiting, worker_id="w2", host="h") is not None
    assert engine.store.get(holder).lock_key == "repo:a"
    assert engine.store.claim(holder, worker_id="w1", host="h") is None


def test_request_cancel_running_run_keeps_its_lock_key(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    holder, waiting = submit_keyed(engine), submit_keyed(engine)
    engine.store.claim(holder, worker_id="w1", host="h")

    # Act
    engine.store.request_cancel(holder)

    # Assert
    assert engine.store.claim(waiting, worker_id="w2", host="h") is None


def test_claim_two_workers_racing_for_one_lock_key_only_one_wins(tmp_path: Path) -> None:
    # Arrange: each worker goes for its own run of the same key
    engine = make_engine(tmp_path)

    for _ in range(10):
        runs = [submit_keyed(engine), submit_keyed(engine)]
        start = threading.Barrier(2)
        won: list[str] = []

        def race(run_id: str, start: threading.Barrier = start, won: list[str] = won) -> None:
            start.wait()
            if engine.store.claim(run_id, worker_id=run_id, host="h") is not None:
                won.append(run_id)

        threads = [threading.Thread(target=race, args=(run_id,)) for run_id in runs]

        # Act
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        # Assert
        assert len(won) == 1
        for run_id in runs:
            engine.store.claim(run_id, worker_id="w", host="h")
            engine.store.finish(run_id, RunStatus.SUCCEEDED)


def test_upgrade_upgrades_a_database_whose_queued_run_has_no_lock_key(tmp_path: Path) -> None:
    # Arrange: a database from before lock keys, with one queued run
    first = tmp_path / "old" / "0001_task_runs.sql"
    first.parent.mkdir()
    first.write_text(CORE_MIGRATIONS.folder.joinpath(first.name).read_text(encoding="utf-8"), encoding="utf-8")
    clock = FakeClock()
    with closing(connect(tmp_path / "app.db")) as conn:
        apply_migrations(conn, [MigrationSource(CORE_MIGRATIONS.name, first.parent)], clock)
        conn.execute(
            "INSERT INTO task_runs (run_id, task, params, tracking_id, status, max_attempts, created_at)"
            " VALUES ('run-old', 'repo-task', '{}', 'trk', 'queued', 3, '2026-12-12T10:00:00.000+00:00')"
        )
    store = RunStore(tmp_path / "app.db", clock)

    # Act
    applied = Schema(tmp_path / "app.db", clock).upgrade(tmp_path / "migrate.lock")
    claimed = store.claim("run-old", worker_id="w1", host="h")

    # Assert
    assert applied == ["core/0002_task_runs_lock_key.sql", "core/0003_run_alerts.sql"]
    assert claimed is not None
    assert (claimed.status, claimed.lock_key) == (RunStatus.RUNNING, "")


# Changing runs


def test_release_claim_returns_run_to_queue_without_counting(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}))

    # Act
    released = engine.store.release_claim(run.run_id)

    # Assert
    record = engine.store.get(run.run_id)
    assert released
    assert (record.status, record.attempt, record.worker_id) == (RunStatus.QUEUED, 0, None)


def test_request_cancel_queued_run_is_cancelled_at_once(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = submit(engine, "echo", {"text": "a"})

    # Act
    cancelled = engine.store.request_cancel(run.run_id)

    # Assert
    assert (cancelled.status, cancelled.error_code, cancelled.cancel_requested) == (
        RunStatus.CANCELLED,
        "cancelled",
        True,
    )
    assert cancelled.finished_at


def test_request_cancel_running_run_only_sets_the_flag(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}))

    # Act
    record = engine.store.request_cancel(run.run_id)

    # Assert
    assert (record.status, record.cancel_requested) == (RunStatus.RUNNING, True)
    assert engine.store.is_cancel_requested(run.run_id)


def test_request_cancel_finished_or_unknown_run_raises(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = submit(engine, "echo", {"text": "a"})
    engine.store.request_cancel(run.run_id)

    # Act / Assert
    with pytest.raises(InvalidRunStateError, match="already cancelled"):
        engine.store.request_cancel(run.run_id)
    with pytest.raises(RunNotFoundError):
        engine.store.request_cancel("run-missing")
    assert not engine.store.is_cancel_requested("run-missing")


def test_set_priority_only_changes_a_queued_run(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    queued = submit(engine, "echo", {"text": "a"})
    running = claim(engine, submit(engine, "echo", {"text": "b"}))

    # Act
    changed = engine.store.set_priority(queued.run_id, 7)

    # Assert
    assert changed.priority == 7
    with pytest.raises(InvalidRunStateError, match="only a queued run's priority can change"):
        engine.store.set_priority(running.run_id, 7)


def test_finish_records_result_once(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "a"}))

    # Act
    first = engine.store.finish(run.run_id, RunStatus.SUCCEEDED, exit_code=0, result={"rows": 2})
    second = engine.store.finish(run.run_id, RunStatus.FAILED, error_code="x")

    # Assert
    record = engine.store.get(run.run_id)
    assert (first, second) == (True, False)
    assert (record.status, record.result, record.exit_code, record.error_code) == (
        RunStatus.SUCCEEDED,
        {"rows": 2},
        0,
        None,
    )
    assert record.finished


def test_requeue_waits_until_not_before(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    run = claim(engine, submit(engine, "flaky"))

    # Act
    engine.store.requeue(run.run_id, delay_seconds=30, error_code="timeout", error_message="slow")

    # Assert
    record = engine.store.get(run.run_id)
    assert (record.status, record.attempt, record.error_code) == (RunStatus.QUEUED, 1, "timeout")
    assert engine.store.next_ready() is None
    clock.advance(30)
    assert engine.store.next_ready() is not None


def test_count_started_since_counts_recent_starts(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    claim(engine, submit(engine, "echo", {"text": "a"}))
    clock.advance(90)
    claim(engine, submit(engine, "echo", {"text": "b"}))

    # Act / Assert
    assert engine.store.count_started_since(60) == 1
    assert engine.store.count_started_since(120) == 2


def test_steps_are_numbered_and_recorded(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "steps"))

    # Act
    first = engine.store.step_started(run.run_id, 1, "download")
    engine.store.step_finished(run.run_id, first, StepStatus.SUCCEEDED, duration_ms=1.5)
    second = engine.store.step_started(run.run_id, 1, "save")
    engine.store.step_finished(
        run.run_id, second, StepStatus.FAILED, duration_ms=2, error_code="x", error_message="bad"
    )

    # Assert
    steps = engine.store.steps(run.run_id)
    assert [(s.seq, s.name, s.status, s.error_code) for s in steps] == [
        (1, "download", StepStatus.SUCCEEDED, None),
        (2, "save", StepStatus.FAILED, "x"),
    ]
    assert steps[0].duration_ms == 1.5


def test_prune_deletes_only_old_finished_runs(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock)
    old = submit(engine, "echo", {"text": "old"})
    engine.store.request_cancel(old.run_id)
    queued = submit(engine, "echo", {"text": "waiting"})
    clock.advance(31 * 86400)
    recent = submit(engine, "echo", {"text": "recent"})
    engine.store.request_cancel(recent.run_id)

    # Act
    removed = engine.store.prune(older_than_days=30)

    # Assert
    assert removed == 1
    assert {r.run_id for r in engine.store.list_runs()} == {queued.run_id, recent.run_id}


def test_describe_shows_status_attempts_and_error(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path, scopes={"alpha": {}})
    run = submit(engine, "per-scope", scope="alpha")
    engine.store.request_cancel(run.run_id)

    # Act
    line = engine.store.get(run.run_id).describe()

    # Assert
    assert line.startswith(f"{run.run_id} CANCELLED per-scope scope=alpha priority=0 attempt=0/3")
    assert line.endswith("[cancelled] Cancelled before it started")
