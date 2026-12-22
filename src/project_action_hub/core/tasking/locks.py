"""OS file locks. The operating system releases them when the process holding them ends, however it ends, so a
crash or a kill never leaves a stale lock behind and nothing has to check process IDs.

    <metadata_dir>/locks/slots/slot-<n>.lock    one per tasks.max_concurrent: a run holds one, an exclusive run all
    <metadata_dir>/locks/runs/<run_id>.lock     held by the process executing the run: tells a live run from a dead one
    <metadata_dir>/locks/workers/<id>.lock      held by a worker while it lives: tells whether its runs are orphans
    <metadata_dir>/locks/migrate.lock           held while schema migrations are applied

is_locked() looks at a lock by taking it for a moment, shared: any number of processes can look at once without seeing
each other, but whoever takes the lock at that moment is refused. So take a lock others look at with acquire(), which
tries again, not with a single try_acquire().
"""

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

WORKER_LOCK_WAIT_SECONDS = 5.0
CONSOLE_WORKER_PREFIX = "console-"  # worker IDs of console `--now` runs: they hold a worker lock but start no other run

if sys.platform == "win32":  # pragma: no cover - platform branch
    import ctypes
    import msvcrt
    from ctypes import wintypes

    LOCKFILE_FAIL_IMMEDIATELY = 1
    OVERLAPPED_BYTES = 32  # an OVERLAPPED structure; all zero: the lock starts at the file's first byte
    _lock_file_ex = ctypes.WinDLL("kernel32", use_last_error=True).LockFileEx
    _lock_file_ex.argtypes = [wintypes.HANDLE, *[wintypes.DWORD] * 4, ctypes.c_void_p]
    _lock_file_ex.restype = wintypes.BOOL

    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _lock_shared(fd: int) -> None:
        overlapped = ctypes.create_string_buffer(OVERLAPPED_BYTES)
        if not _lock_file_ex(msvcrt.get_osfhandle(fd), LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, overlapped):
            raise ctypes.WinError(ctypes.get_last_error())

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:  # pragma: no cover - platform branch
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _lock_shared(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    """An exclusive lock on one file. Not shared between threads of a process: each holder makes its own."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def try_acquire(self) -> bool:
        """Take the lock if it's free; False when another holder has it. Never waits."""
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock(fd)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def acquire(self, timeout: float, poll: float = 0.05) -> bool:
        """Wait up to `timeout` seconds for the lock."""
        deadline = time.monotonic() + timeout
        while not self.try_acquire():
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            _unlock(fd)
        finally:
            os.close(fd)

    @contextmanager
    def hold(self, timeout: float) -> Iterator[FileLock]:
        """Hold the lock for the block; TimeoutError when it can't be taken in `timeout` seconds."""
        if not self.acquire(timeout):
            raise TimeoutError(f"Couldn't lock {self.path} within {timeout:g} s")
        try:
            yield self
        finally:
            self.release()


def is_locked(path: Path) -> bool:
    """Whether another holder has the lock on `path`, without creating the file when it's missing. A file that can't
    be opened (Windows refuses while it's being deleted) counts as locked: nobody may take its holder for dead."""
    try:
        fd = os.open(path, os.O_RDWR)
    except FileNotFoundError:
        return False
    except PermissionError:
        return True
    try:
        _lock_shared(fd)
    except OSError:
        return True
    else:
        _unlock(fd)
        return False
    finally:
        os.close(fd)


class SlotLocks:
    """`count` slot locks shared by every process using the same folder: the limit on runs at once."""

    def __init__(self, folder: Path, count: int) -> None:
        self.folder = folder
        self.count = count

    def paths(self) -> list[Path]:
        return [self.folder / f"slot-{n}.lock" for n in range(self.count)]

    def acquire(self, *, exclusive: bool, reserved: int = 0) -> list[FileLock] | None:
        """One slot, or every slot when `exclusive`, or None when there aren't enough free. `reserved` slots are
        left for runs that hold no lock of their own (orphans of a stopped worker), so they still count."""
        taken: list[FileLock] = []
        for path in self.paths():
            lock = FileLock(path)
            if lock.try_acquire():
                taken.append(lock)
        needed = self.count if exclusive else 1
        usable = len(taken) - reserved
        if usable < needed or (exclusive and reserved):
            release_all(taken)
            return None
        keep, extra = taken[:needed], taken[needed:]
        release_all(extra)
        return keep

    def free(self) -> int:
        return sum(not is_locked(path) for path in self.paths())


def release_all(locks: list[FileLock]) -> None:
    for lock in locks:
        lock.release()


@dataclass(frozen=True)
class LockFolder:
    root: Path  # <metadata_dir>/locks
    slot_count: int

    @property
    def slots(self) -> SlotLocks:
        return SlotLocks(self.root / "slots", self.slot_count)

    def run_lock_path(self, run_id: str) -> Path:
        return self.runs / f"{run_id}.lock"

    def run_pids_path(self, run_id: str) -> Path:
        """The run's pids file: the programs its process is running (see core.pids_file)."""
        return self.runs / f"{run_id}.pids"

    def worker_lock_path(self, worker_id: str) -> Path:
        return self.workers / f"{worker_id}.lock"

    @property
    def runs(self) -> Path:
        """The folder of every run's lock and pids file."""
        return self.root / "runs"

    @property
    def workers(self) -> Path:
        return self.root / "workers"

    def live_workers(self) -> int:
        """How many workers are running: the held worker locks, without those of console `--now` runs."""
        return sum(
            is_locked(path) for path in self.workers.glob("*.lock") if not path.name.startswith(CONSOLE_WORKER_PREFIX)
        )

    @property
    def migrate_lock_path(self) -> Path:
        return self.root / "migrate.lock"
