"""Tests for the task registry and TaskQueue: what every interface calls."""

from pathlib import Path

import pytest

from helpers.clock import FakeClock
from helpers.engine import claim, make_engine
from project_action_hub.core.exceptions import InvalidRequestError, UnknownTaskError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import NoParams, RunStatus, RunSubmitter, TaskQueue, TaskRegistry

CTX = LogContext.start("trk-q")


def queue(tmp_path: Path, **options: object) -> TaskQueue:
    return TaskQueue(make_engine(tmp_path, **options))  # type: ignore[arg-type]


def test_registry_duplicate_name_raises() -> None:
    # Arrange
    tasks = TaskRegistry()
    tasks.task("a", help="first")(lambda _ctx, _params: None)

    # Act / Assert
    with pytest.raises(ValueError, match="already registered"):
        tasks.task("a", help="again")(lambda _ctx, _params: None)


def test_registry_get_unknown_task_lists_registered_ones() -> None:
    # Arrange
    tasks = TaskRegistry()
    spec_run = tasks.task("b", help="b")(lambda _ctx, _params: None)

    # Act / Assert
    assert tasks.get("b").run is spec_run
    assert tasks.get("b").params is NoParams
    with pytest.raises(UnknownTaskError, match="registered: b"):
        tasks.get("nope")
    with pytest.raises(UnknownTaskError, match="registered: none"):
        TaskRegistry().get("nope")


def test_tasks_lists_registered_tasks_by_name(tmp_path: Path) -> None:
    names = [spec.name for spec in queue(tmp_path).tasks()]
    assert names == sorted(names)
    assert "echo" in names


def test_submit_validates_and_stores_inputs_with_defaults(tmp_path: Path) -> None:
    # Act
    run = queue(tmp_path).submit("echo", {"text": "hi"}, ctx=CTX, source="api")

    # Assert
    assert run.params == {"text": "hi", "times": 1}
    assert (run.tracking_id, run.source) == ("trk-q", "api")


def test_submit_invalid_inputs_raise_and_store_nothing(tmp_path: Path) -> None:
    # Arrange
    tasks = queue(tmp_path)

    # Act / Assert
    with pytest.raises(InvalidRequestError, match=r"Invalid inputs for echo: text: Field required; times: .*integer"):
        tasks.submit("echo", {"times": "x"}, ctx=CTX)
    assert tasks.history() == []


def test_submit_unknown_input_for_no_params_task_raises(tmp_path: Path) -> None:
    with pytest.raises(InvalidRequestError, match="Extra inputs are not permitted"):
        queue(tmp_path).submit("fail", {"surprise": 1}, ctx=CTX)


def test_submit_uses_task_overrides_for_attempts_and_exclusivity(tmp_path: Path) -> None:
    # Arrange
    tasks = queue(tmp_path)

    # Act
    flaky = tasks.submit("flaky", ctx=CTX)
    big = tasks.submit("big", ctx=CTX, priority=4)

    # Assert
    assert (flaky.max_attempts, flaky.exclusive) == (2, False)
    assert (big.max_attempts, big.exclusive, big.priority) == (3, True, 4)


@pytest.mark.parametrize(
    ("task", "scope", "message"),
    [
        ("per-scope", None, "per-scope needs a scope"),
        ("echo", "alpha", "echo doesn't take a scope"),
        ("per-scope", "beta", "No scope 'beta'"),
        ("per-scope", "../x", "isn't a valid name"),
    ],
)
def test_submit_scope_rules_are_enforced(tmp_path: Path, task: str, scope: str | None, message: str) -> None:
    # Arrange
    tasks = queue(tmp_path, scopes={"alpha": {}})

    # Act / Assert
    with pytest.raises(Exception, match=message):
        tasks.submit(task, {"text": "x"} if task == "echo" else None, ctx=CTX, scope=scope)


def test_submit_dry_run_only_for_tasks_that_support_it(tmp_path: Path) -> None:
    # Arrange
    tasks = queue(tmp_path)

    # Act
    run = tasks.submit("echo", {"text": "x"}, ctx=CTX, dry_run=True)

    # Assert
    assert run.dry_run
    with pytest.raises(InvalidRequestError, match="doesn't support a dry run"):
        tasks.submit("fail", ctx=CTX, dry_run=True)


def test_internal_task_is_not_listed_and_is_refused_by_the_queue(tmp_path: Path) -> None:
    # Arrange
    registry = TaskRegistry()
    registry.task("public", help="listed")(lambda _ctx, _params: None)
    registry.task("hidden", help="queue it with its own call", internal=True)(lambda _ctx, _params: None)
    engine = make_engine(tmp_path, registry=registry)
    tasks = TaskQueue(engine)

    # Act
    listed = [spec.name for spec in tasks.tasks()]
    queued = RunSubmitter(engine).submit("hidden", ctx=CTX)

    # Assert
    assert listed == ["public"]
    assert queued.task == "hidden"
    with pytest.raises(InvalidRequestError, match="hidden can't be queued by name: queue it with its own call"):
        tasks.submit("hidden", ctx=CTX)
    with pytest.raises(InvalidRequestError, match="can't be queued by name"):
        tasks.submit_each("hidden", ["alpha"], ctx=CTX)
    assert len(tasks.queued()) == 1


def test_submit_each_queues_one_run_per_scope_after_checking_all(tmp_path: Path) -> None:
    # Arrange
    tasks = queue(tmp_path, scopes={"alpha": {}, "beta": {}})

    # Act
    runs = tasks.submit_each("per-scope", ["alpha", "beta"], ctx=CTX)

    # Assert
    assert [run.scope for run in runs] == ["alpha", "beta"]
    with pytest.raises(InvalidRequestError, match="No scope 'gamma'"):
        tasks.submit_each("per-scope", ["alpha", "gamma"], ctx=CTX)
    assert len(tasks.queued()) == 2


def test_cancel_and_set_priority_go_through_the_store(tmp_path: Path) -> None:
    # Arrange
    engine = make_engine(tmp_path)
    tasks = TaskQueue(engine)
    first = tasks.submit("echo", {"text": "a"}, ctx=CTX)
    second = tasks.submit("echo", {"text": "b"}, ctx=CTX)
    running = claim(engine, tasks.submit("echo", {"text": "c"}, ctx=CTX))

    # Act
    tasks.set_priority(second.run_id, 3, ctx=CTX)
    tasks.cancel(first.run_id, ctx=CTX)
    asked = tasks.cancel(running.run_id, ctx=CTX)

    # Assert
    assert [run.run_id for run in tasks.queued()] == [second.run_id]
    assert tasks.get(first.run_id).status is RunStatus.CANCELLED
    assert (asked.status, asked.cancel_requested) == (RunStatus.RUNNING, True)
    assert [run.run_id for run in tasks.running()] == [running.run_id]
    assert tasks.steps(first.run_id) == []
    assert len(tasks.history(statuses=[RunStatus.QUEUED])) == 1


def test_submit_run_id_holds_the_time_of_the_clock(tmp_path: Path) -> None:
    # Arrange
    clock = FakeClock()

    # Act
    run = TaskQueue(make_engine(tmp_path, clock=clock)).submit("echo", {"text": "x"}, ctx=CTX)

    # Assert
    assert run.run_id.startswith(f"run-{clock.now():%Y%m%d-%H%M%S}-")
