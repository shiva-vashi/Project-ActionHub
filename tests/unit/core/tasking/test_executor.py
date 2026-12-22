"""Tests for execute_run(): how one attempt ends, steps, retries, cancels and locks."""

import logging
from pathlib import Path

import pytest

import project_action_hub.core.tasking.executor as executor_module
from helpers.clock import FakeClock
from helpers.engine import claim, make_engine, submit
from project_action_hub.core.logging import LogContext, LogEvent
from project_action_hub.core.tasking import (
    EXIT_BUSY,
    EXIT_CANCELLED,
    EXIT_FAILED,
    EXIT_OK,
    RunStatus,
    StepStatus,
    TaskContext,
    execute_run,
    run_steps,
)
from project_action_hub.core.tasking.locks import FileLock, release_all


def test_execute_run_success_records_result_output_and_pid(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "ab", "times": 2}))
    caplog.set_level(logging.INFO)

    # Act
    code = execute_run(engine, run.run_id)

    # Assert
    record = engine.store.get(run.run_id)
    assert code == EXIT_OK
    assert (record.status, record.result, record.exit_code) == (
        RunStatus.SUCCEEDED,
        {"text": "abab", "dry_run": False},
        0,
    )
    assert record.pid is not None
    assert (engine.config.paths.output_dir / run.run_id / "echo.txt").read_text(encoding="utf-8") == "abab"
    events = [getattr(r, "event", None) for r in caplog.records]
    assert any(isinstance(e, LogEvent) and e.operation == "task.echo" and e.run_id == run.run_id for e in events)
    assert all(e.tracking_id == "trk-test" for e in events if isinstance(e, LogEvent))


def test_execute_run_permanent_error_fails_without_retry(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "fail"))

    # Act
    code = execute_run(engine, run.run_id)

    # Assert
    record = engine.store.get(run.run_id)
    assert code == EXIT_FAILED
    assert (record.status, record.error_code, record.error_message) == (RunStatus.FAILED, "unknown", "broken input")


def test_execute_run_retryable_error_requeues_with_backoff_until_attempts_run_out(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()
    engine = make_engine(tmp_path, clock=clock, retry_backoff_seconds=10)
    run = submit(engine, "flaky")  # max_attempts=2

    # Act: attempt 1
    claim(engine, run)
    first = execute_run(engine, run.run_id)
    after_first = engine.store.get(run.run_id)
    clock.advance(10)
    # attempt 2
    claim(engine, run)
    second = execute_run(engine, run.run_id)

    # Assert
    assert (first, after_first.status, after_first.error_code) == (EXIT_FAILED, RunStatus.QUEUED, "timeout")
    assert after_first.not_before == "2026-12-12T10:00:10.000+00:00"
    record = engine.store.get(run.run_id)
    assert (second, record.status, record.attempt) == (EXIT_FAILED, RunStatus.FAILED, 2)


def test_execute_run_steps_are_recorded_and_failure_names_the_step(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path, max_attempts=1)
    run = claim(engine, submit(engine, "steps"))

    # Act
    execute_run(engine, run.run_id)

    # Assert
    steps = engine.store.steps(run.run_id)
    assert [(s.name, s.status) for s in steps] == [
        ("download", StepStatus.SUCCEEDED),
        ("save", StepStatus.SUCCEEDED),
        ("publish", StepStatus.FAILED),
    ]
    assert (steps[2].error_code, steps[2].error_message) == ("connection", "refused")
    assert engine.store.get(run.run_id).status is RunStatus.FAILED


def test_execute_run_cancel_between_steps_stops_at_next_step(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "cancel-me"))

    # Act
    code = execute_run(engine, run.run_id)

    # Assert
    record = engine.store.get(run.run_id)
    assert (code, record.status, record.error_code) == (EXIT_CANCELLED, RunStatus.CANCELLED, "cancelled")
    assert [s.name for s in engine.store.steps(run.run_id)] == ["first"]


def test_execute_run_cancel_raised_inside_step_marks_step_cancelled(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "stop-inside"))

    # Act
    code = execute_run(engine, run.run_id)

    # Assert
    assert code == EXIT_CANCELLED
    assert [s.status for s in engine.store.steps(run.run_id)] == [StepStatus.CANCELLED]


def test_execute_run_cancel_requested_before_start_never_runs_the_task(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "x"}))
    engine.store.request_cancel(run.run_id)

    # Act
    code = execute_run(engine, run.run_id)

    # Assert
    assert code == EXIT_CANCELLED
    assert not (engine.config.paths.output_dir / run.run_id / "echo.txt").exists()


def test_execute_run_keyboard_interrupt_is_recorded_then_raised(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "interrupt"))

    # Act / Assert
    with pytest.raises(KeyboardInterrupt):
        execute_run(engine, run.run_id)
    record = engine.store.get(run.run_id)
    assert (record.status, record.error_code, record.error_message) == (
        RunStatus.FAILED,
        "interrupted",
        "KeyboardInterrupt",
    )


def test_execute_run_scoped_run_uses_its_scope_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.delenv("APP_ENV", raising=False)
    engine = make_engine(tmp_path, scopes={"alpha": {"app": {"name": "alpha-app"}}})
    run = claim(engine, submit(engine, "per-scope", scope="alpha"))

    # Act
    execute_run(engine, run.run_id)

    # Assert
    assert engine.store.get(run.run_id).result == "alpha-app"


def test_execute_run_unknown_task_or_bad_stored_inputs_fail(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    unknown = engine.store.enqueue(run_id="run-u", task="gone", params={}, tracking_id="t", max_attempts=1)
    bad = engine.store.enqueue(run_id="run-b", task="echo", params={"times": 1}, tracking_id="t", max_attempts=1)
    claim(engine, unknown)
    claim(engine, bad)

    # Act
    codes = (execute_run(engine, "run-u"), execute_run(engine, "run-b"))

    # Assert
    assert codes == (EXIT_FAILED, EXIT_FAILED)
    assert (engine.store.get("run-u").error_code, engine.store.get("run-b").error_code) == ("config", "validation")


def test_execute_run_not_running_or_locked_elsewhere_is_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    queued = submit(engine, "echo", {"text": "x"})
    running = claim(engine, submit(engine, "echo", {"text": "y"}))
    holder = FileLock(engine.locks.run_lock_path(running.run_id))
    holder.try_acquire()

    monkeypatch.setattr(executor_module, "RUN_LOCK_WAIT_SECONDS", 0.05)

    # Act
    not_claimed = execute_run(engine, queued.run_id)
    locked = execute_run(engine, running.run_id)
    holder.release()

    # Assert
    assert (not_claimed, locked) == (EXIT_BUSY, EXIT_BUSY)
    assert engine.store.get(running.run_id).status is RunStatus.RUNNING


def test_execute_run_hold_slots_busy_returns_run_to_queue(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path, max_concurrent=1)
    run = claim(engine, submit(engine, "echo", {"text": "x"}))
    taken = engine.locks.slots.acquire(exclusive=False)
    assert taken is not None

    # Act
    code = execute_run(engine, run.run_id, hold_slots=True)
    release_all(taken)

    # Assert
    record = engine.store.get(run.run_id)
    assert code == EXIT_BUSY
    assert (record.status, record.attempt) == (RunStatus.QUEUED, 0)


def test_execute_run_hold_slots_free_takes_and_releases_them(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path, max_concurrent=2)
    run = claim(engine, submit(engine, "big"))

    # Act
    code = execute_run(engine, run.run_id, hold_slots=True)

    # Assert
    assert code == EXIT_OK
    assert engine.locks.slots.free() == 2


def test_run_steps_runs_each_step_in_order(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    run = claim(engine, submit(engine, "echo", {"text": "x"}))
    seen: list[str] = []
    ctx = TaskContext(
        run=run,
        log=LogContext.start("trk-steps"),
        config=engine.config,
        output_dir=tmp_path,
        tracker=engine.store,
        clock=engine.clock,
    )

    # Act
    run_steps(ctx, [("one", lambda _c, log: seen.append(log.step)), ("two", lambda _c, log: seen.append(log.step))])

    # Assert
    assert seen == ["one", "two"]
    assert [s.name for s in engine.store.steps(run.run_id)] == ["one", "two"]
