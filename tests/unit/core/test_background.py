"""Tests for BackgroundWork: one piece of work at a time, and none after stop()."""

import threading

from project_action_hub.core.background import BackgroundWork

WAIT = 5.0


def test_ready_while_work_goes_on_is_false_until_it_ends() -> None:
    # Arrange
    work, release = BackgroundWork("test"), threading.Event()
    before = work.ready

    def wait() -> None:
        release.wait(WAIT)

    # Act
    work.start(wait)
    during = work.ready
    release.set()
    work.stop(WAIT)

    # Assert
    assert (before, during) == (True, False)


def test_stop_waits_for_the_work_and_allows_no_more() -> None:
    # Arrange
    work, done = BackgroundWork("test"), threading.Event()
    work.start(done.set)

    # Act
    work.stop(WAIT)

    # Assert
    assert done.is_set()
    assert (work.stopping, work.ready) == (True, False)


def test_stop_without_any_work_returns() -> None:
    # Arrange
    work = BackgroundWork("test")

    # Act
    work.stop(WAIT)

    # Assert
    assert work.stopping
