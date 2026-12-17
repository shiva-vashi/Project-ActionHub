"""Tests for file locks and lock slots (in one process: each FileLock is its own holder)."""

from pathlib import Path

import pytest

from project_action_hub.core.tasking.locks import FileLock, LockFolder, SlotLocks, is_locked, release_all


def test_try_acquire_second_holder_is_refused_until_release(tmp_path: Path) -> None:
    # Arrange
    first, second = FileLock(tmp_path / "a.lock"), FileLock(tmp_path / "a.lock")

    # Act / Assert
    assert first.try_acquire()
    assert first.try_acquire()  # already held: still true
    assert not second.try_acquire()
    first.release()
    assert second.try_acquire()
    second.release()
    second.release()  # releasing twice is harmless
    assert not second.held


def test_acquire_times_out_while_held(tmp_path: Path) -> None:
    # Arrange
    holder = FileLock(tmp_path / "a.lock")
    holder.try_acquire()

    # Act
    got = FileLock(tmp_path / "a.lock").acquire(timeout=0.1, poll=0.02)

    # Assert
    assert not got
    holder.release()


def test_hold_releases_after_block_and_raises_when_busy(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "a.lock"

    # Act / Assert
    with FileLock(path).hold(timeout=1):
        assert is_locked(path)
        with pytest.raises(TimeoutError, match="Couldn't lock"), FileLock(path).hold(timeout=0.05):
            pass  # pragma: no cover
    assert not is_locked(path)


def test_is_locked_missing_file_is_free_and_not_created(tmp_path: Path) -> None:
    # Act
    locked = is_locked(tmp_path / "missing.lock")

    # Assert
    assert not locked
    assert not (tmp_path / "missing.lock").exists()


def test_slots_non_exclusive_takes_one_slot_each_until_full(tmp_path: Path) -> None:
    # Arrange
    slots = SlotLocks(tmp_path, 2)

    # Act
    first = slots.acquire(exclusive=False)
    second = slots.acquire(exclusive=False)
    third = slots.acquire(exclusive=False)

    # Assert
    assert first is not None
    assert second is not None
    assert (len(first), len(second), third) == (1, 1, None)
    assert slots.free() == 0
    release_all(first + second)
    assert slots.free() == 2


def test_slots_exclusive_needs_every_slot(tmp_path: Path) -> None:
    # Arrange
    slots = SlotLocks(tmp_path, 3)
    one = slots.acquire(exclusive=False)
    assert one is not None

    # Act
    blocked = slots.acquire(exclusive=True)
    release_all(one)
    everything = slots.acquire(exclusive=True)

    # Assert
    assert blocked is None
    assert everything is not None
    assert len(everything) == 3
    assert slots.acquire(exclusive=False) is None
    release_all(everything)


def test_slots_reserved_slots_are_left_free(tmp_path: Path) -> None:
    # Arrange
    slots = SlotLocks(tmp_path, 2)

    # Act
    first = slots.acquire(exclusive=False, reserved=1)
    second = slots.acquire(exclusive=False, reserved=1)
    exclusive = SlotLocks(tmp_path, 2).acquire(exclusive=True, reserved=1)

    # Assert
    assert first is not None
    assert (second, exclusive) == (None, None)
    release_all(first)


def test_lock_folder_paths_are_under_root(tmp_path: Path) -> None:
    # Arrange
    folder = LockFolder(tmp_path, 4)

    # Act / Assert
    assert folder.slots.count == 4
    assert folder.run_lock_path("run-1") == tmp_path / "runs" / "run-1.lock"
    assert folder.worker_lock_path("w") == tmp_path / "workers" / "w.lock"
    assert folder.migrate_lock_path == tmp_path / "migrate.lock"
