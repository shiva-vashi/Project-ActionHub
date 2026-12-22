"""Tests for the alert outbox: which ends queue an alert, and claiming, retrying and dropping them."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from helpers.alerts import alerts_environ
from helpers.clock import FakeClock
from helpers.config import write_config_dir
from helpers.engine import build_registry, claim, submit
from project_action_hub.core.config import load_config
from project_action_hub.core.exceptions import StorageError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import AlertOutbox, Engine, RunStatus, execute_run, open_engine, reconcile_orphans
from project_action_hub.core.tasking.alerts import CLAIM_SECONDS, KEEP_SECONDS, MAX_TRIES, RETRY_SECONDS

BOTH = ("discord", "slack")


def engine_with(tmp_path: Path, *services: str, **settings: object) -> tuple[Engine, FakeClock]:
    clock = FakeClock()
    config = load_config(config_dir=write_config_dir(tmp_path), environ=alerts_environ(*services, **settings))
    return open_engine(config, build_registry(), clock=clock), clock


def outbox(engine: Engine) -> AlertOutbox:
    return AlertOutbox(engine.store.path, engine.clock)


def queued(engine: Engine) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(engine.store.path)) as conn:
        return conn.execute("SELECT run_id, service FROM run_alerts ORDER BY rowid").fetchall()


def failed_run(engine: Engine) -> str:
    """A run that ended failed, which queues its alerts."""
    run = claim(engine, submit(engine, "fail"))
    execute_run(engine, run.run_id)
    return run.run_id


# Which ends queue an alert


def test_finish_failed_run_queues_one_alert_per_enabled_service(tmp_path: Path) -> None:
    # Arrange
    engine, _ = engine_with(tmp_path, *BOTH)

    # Act
    run_id = failed_run(engine)
    again = engine.store.finish(run_id, RunStatus.FAILED)  # someone else recording the same end

    # Assert
    assert not again
    assert queued(engine) == [(run_id, "discord"), (run_id, "slack")]


def test_finish_alerts_off_queues_none(tmp_path: Path) -> None:
    engine, _ = engine_with(tmp_path)
    failed_run(engine)
    assert queued(engine) == []


def test_finish_retried_attempt_queues_none_until_the_last_one_fails(tmp_path: Path) -> None:
    # Arrange: flaky fails with a retryable error and has two attempts
    engine, clock = engine_with(tmp_path, "discord")
    run = submit(engine, "flaky")

    # Act
    claim(engine, run)
    execute_run(engine, run.run_id)
    after_first = queued(engine)
    clock.advance(3600)
    claim(engine, run)
    execute_run(engine, run.run_id)

    # Assert
    assert after_first == []
    assert queued(engine) == [(run.run_id, "discord")]


def test_finish_cancelled_runs_queue_none(tmp_path: Path) -> None:
    # Arrange
    engine, _ = engine_with(tmp_path, "discord", on_success=True)
    waiting, running = submit(engine, "echo", {"text": "a"}), claim(engine, submit(engine, "cancel-me"))

    # Act
    engine.store.request_cancel(waiting.run_id)
    execute_run(engine, running.run_id)

    # Assert
    assert engine.store.get(running.run_id).status is RunStatus.CANCELLED
    assert queued(engine) == []


@pytest.mark.parametrize("on_success", [False, True])
def test_finish_succeeded_run_queues_one_only_when_asked(tmp_path: Path, on_success: bool) -> None:
    # Arrange
    engine, _ = engine_with(tmp_path, "discord", on_success=on_success)
    run = claim(engine, submit(engine, "echo", {"text": "a"}))

    # Act
    execute_run(engine, run.run_id)

    # Assert
    assert queued(engine) == ([(run.run_id, "discord")] if on_success else [])


def test_reconcile_orphans_abandoned_run_queues_one_however_often_it_is_checked(tmp_path: Path) -> None:
    # Arrange: its worker and its process are gone
    engine, _ = engine_with(tmp_path, "discord")
    run = claim(engine, submit(engine, "echo", {"text": "a"}), "w-dead")

    # Act
    for _ in range(3):
        reconcile_orphans(engine, LogContext.start())

    # Assert
    assert engine.store.get(run.run_id).error_code == "abandoned"
    assert queued(engine) == [(run.run_id, "discord")]


def test_finish_alert_that_cannot_be_queued_records_neither(tmp_path: Path) -> None:
    # Arrange: one transaction, so an end is never recorded without its alert
    engine, _ = engine_with(tmp_path, "discord")
    run = claim(engine, submit(engine, "echo", {"text": "a"}))
    with closing(sqlite3.connect(engine.store.path)) as conn:
        conn.execute("DROP TABLE run_alerts")

    # Act
    with pytest.raises(StorageError, match="run_alerts"):
        engine.store.finish(run.run_id, RunStatus.FAILED)

    # Assert
    assert engine.store.get(run.run_id).status is RunStatus.RUNNING


def test_prune_deletes_the_alerts_of_deleted_runs(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    failed_run(engine)
    clock.advance(31 * 86400)

    # Act
    engine.store.prune(older_than_days=30)

    # Assert
    assert queued(engine) == []


# Sending


def test_claim_holds_the_alert_until_the_claim_runs_out(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    run_id = failed_run(engine)
    box = outbox(engine)

    # Act: the sender that claimed it dies
    first = box.claim(BOTH)
    second = box.claim(BOTH)
    due_meanwhile = box.due(BOTH)
    clock.advance(CLAIM_SECONDS)
    after = box.claim(BOTH)

    # Assert
    assert first is not None
    assert (first.run.run_id, first.service, first.tries) == (run_id, "discord", 1)
    assert (second, due_meanwhile) == (None, False)
    assert after is not None
    assert after.tries == 2


def test_claim_takes_only_the_given_services(tmp_path: Path) -> None:
    # Arrange: discord was turned off since
    engine, _ = engine_with(tmp_path, "discord")
    failed_run(engine)

    # Act / Assert
    assert not outbox(engine).due(["slack"])
    assert outbox(engine).claim(["slack"]) is None


def test_sent_by_a_sender_whose_claim_ran_out_leaves_the_new_claim(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    failed_run(engine)
    box = outbox(engine)
    late = box.claim(BOTH)
    clock.advance(CLAIM_SECONDS)
    current = box.claim(BOTH)
    assert late is not None
    assert current is not None

    # Act
    box.sent(late)
    left_by_late = len(queued(engine))
    box.sent(current)

    # Assert
    assert left_by_late == 1
    assert queued(engine) == []


def test_failed_waits_longer_each_time_then_gives_up(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    failed_run(engine)
    box = outbox(engine)
    outcomes = []

    # Act
    for number in range(MAX_TRIES):
        alert = box.claim(BOTH)
        assert alert is not None
        outcomes.append(box.failed(alert))
        wait = RETRY_SECONDS * 4**number
        clock.advance(wait - 1)
        assert not box.due(BOTH)
        clock.advance(1)

    # Assert
    assert outcomes == [True] * (MAX_TRIES - 1) + [False]
    assert queued(engine) == []


def test_drop_stale_deletes_old_alerts_only(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    old = failed_run(engine)
    clock.advance(KEEP_SECONDS + 1)
    new = failed_run(engine)

    # Act
    dropped = outbox(engine).drop_stale(BOTH)

    # Assert
    assert dropped == [(old, "discord")]
    assert queued(engine) == [(new, "discord")]


def test_drop_stale_deletes_an_alert_whose_every_sender_died(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    run_id = failed_run(engine)
    box = outbox(engine)
    for _ in range(MAX_TRIES):
        assert box.drop_stale(BOTH) == []
        assert box.claim(BOTH) is not None
        clock.advance(CLAIM_SECONDS)

    # Act / Assert
    assert box.drop_stale(BOTH) == [(run_id, "discord")]
