"""Tests for file locks and lock slots (in one process: each FileLock is its own holder)."""

import os
import threading
from pathlib import Path

import pytest

from project_action_hub.core.tasking.locks import (
    FileLock,
    LockFolder,
    SlotLocks,
    _lock_shared,
    is_locked,
    release_all,
)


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


def test_is_locked_free_lock_looks_free_to_everyone_looking_at_once(tmp_path: Path) -> None:
    # Arrange: another process is looking at the lock, holding it shared for that moment
    path = tmp_path / "a.lock"
    path.touch()
    fd = os.open(path, os.O_RDWR)
    _lock_shared(fd)

    # Act
    locked = is_locked(path)
    taken = FileLock(path).try_acquire()
    os.close(fd)

    # Assert: only a taker is refused, which is why it tries again
    assert not locked
    assert not taken
    assert FileLock(path).acquire(timeout=5)


def test_is_locked_file_that_cant_be_opened_counts_as_locked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: Windows refuses to open a file while it's being deleted
    def refuse(*_: object) -> int:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("project_action_hub.core.tasking.locks.os.open", refuse)

    # Act / Assert
    assert is_locked(tmp_path / "a.lock")


def test_live_workers_counts_held_worker_locks_only(tmp_path: Path) -> None:
    # Arrange: two workers, a console --now run, and the file of a worker that's gone
    folder = LockFolder(tmp_path, 1)
    before = folder.live_workers()
    held = [FileLock(folder.worker_lock_path(name)) for name in ("w-1", "w-2", "console-pc-1")]
    for lock in held:
        lock.try_acquire()
    folder.worker_lock_path("w-gone").touch()

    # Act
    running = folder.live_workers()
    release_all(held)

    # Assert
    assert (before, running, folder.live_workers()) == (0, 2, 0)


def test_acquire_succeeds_while_others_keep_looking(tmp_path: Path) -> None:
    # Arrange: threads that look at the workers' locks without a pause
    folder = LockFolder(tmp_path, 1)
    stop = threading.Event()

    def look() -> None:
        while not stop.is_set():
            folder.live_workers()

    lookers = [threading.Thread(target=look) for _ in range(3)]
    for thread in lookers:
        thread.start()

    # Act
    locks = [FileLock(folder.worker_lock_path(f"w-{n}")) for n in range(20)]
    taken = [lock.acquire(timeout=5, poll=0.001) for lock in locks]
    stop.set()
    for thread in lookers:
        thread.join()

    # Assert
    assert all(taken)
    release_all(locks)
