"""Killing a process together with every process it started, and the pids file a run's process keeps of the programs
it started.

A run's process runs a program as a grandchild of the worker. When the run's process ends before it can stop that
program (it was killed, or it crashed), someone else has to: it reads the run's pids file and kills each program's
tree.

    record_pid(pids_file, process.pid)    # the run's process, once the program started
    forget_pid(pids_file, process.pid)    # the run's process, once the program ended
    kill_recorded(pids_file)              # whoever cleans up after the run's process

The system reuses process IDs, so each one is recorded with the process's identity, which holds the time it was created
(process_identity). kill_recorded() kills only a process whose identity still matches. A line of the file is
`<pid> <identity>`, or only `<pid>` when the identity couldn't be read, as older versions wrote it.

On POSIX a recorded program must lead its own process group (start_new_session=True), which is killed whole.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

KILL_WAIT_SECONDS = 5.0  # how long a killed program may take to end
KILL_POLL_SECONDS = 0.02

if sys.platform == "win32":  # pragma: no cover - platform branch
    import ctypes
    from ctypes import wintypes

    SYNCHRONIZE = 0x00100000
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ERROR_INVALID_PARAMETER = 87  # what OpenProcess says when no process has the ID
    WAIT_OBJECT_0 = 0
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    @contextmanager
    def _open_process(pid: int) -> Iterator[int]:
        """A handle on the process. While it's open, the system doesn't give the ID to another process."""
        handle = _kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            if ctypes.get_last_error() == ERROR_INVALID_PARAMETER:
                raise ProcessLookupError(f"No process {pid}")
            raise PermissionError(f"Process {pid} can't be looked at")
        try:
            yield handle
        finally:
            _kernel32.CloseHandle(handle)

    def _identity(pid: int) -> str | None:
        with _open_process(pid) as handle:
            if _kernel32.WaitForSingleObject(handle, 0) == WAIT_OBJECT_0:
                raise ProcessLookupError(f"Process {pid} has ended")  # something still has a handle on it
            created, *others = (wintypes.FILETIME() for _ in range(4))
            if not _kernel32.GetProcessTimes(handle, created, *others):
                return None
            return f"win:{created.dwHighDateTime << 32 | created.dwLowDateTime}"

    @contextmanager
    def _keep_pid(pid: int) -> Iterator[None]:
        """Stop the system from reusing the ID for the block, when the process can be opened."""
        with contextlib.ExitStack() as stack:
            with contextlib.suppress(OSError):
                stack.enter_context(_open_process(pid))
            yield

else:  # pragma: no cover - platform branch

    def _identity(pid: int) -> str | None:
        if sys.platform != "linux":
            os.kill(pid, 0)  # ProcessLookupError when it's gone
            return None  # macOS: the standard library can't tell when it was created
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError as exc:
            raise ProcessLookupError(f"No process {pid}") from exc
        fields = stat.rpartition(")")[2].split()  # after the name, which may hold spaces and brackets
        state, started = fields[0], fields[19]  # started: clock ticks since the boot
        if state in "ZX":
            raise ProcessLookupError(f"Process {pid} has ended")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        return f"linux:{boot}:{started}"

    @contextmanager
    def _keep_pid(pid: int) -> Iterator[None]:  # noqa: ARG001 - nothing holds an ID here; the check is just before the kill
        yield


@dataclass(frozen=True)
class KillReport:
    """What kill_recorded() did, by process ID. A recorded program that had already ended is in none of them."""

    killed: tuple[int, ...] = ()
    unsure: tuple[int, ...] = ()  # left alone: a process has the ID, but nothing tells whether it's the program
    alive: tuple[int, ...] = ()  # still running after the kill


def process_identity(pid: int) -> str | None:
    """What tells the process apart from any other that had or gets its ID. None when it can't be read;
    ProcessLookupError when no such process is running."""
    try:
        return _identity(pid)
    except ProcessLookupError:
        raise
    except OSError:
        return None


def kill_process_tree(pid: int) -> None:
    """Kill the process `pid` and every process it started. Nothing happens when it has already ended."""
    if sys.platform == "win32":  # pragma: no cover - platform branch
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
        subprocess.run(  # noqa: S603 - a fixed system program and a process ID
            [str(taskkill), "/T", "/F", "/PID", str(pid)], capture_output=True, check=False
        )
    else:  # pragma: no cover - platform branch
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


def recorded_pids(path: Path) -> list[int]:
    """The process IDs in the pids file, in the order they were recorded; [] when there's no file."""
    return [pid for pid, _ in _read(path)]


def record_pid(path: Path, pid: int) -> None:
    """Add `pid` and its process's identity to the pids file, creating it when needed."""
    try:
        identity = process_identity(pid)
    except ProcessLookupError:
        identity = None  # it has ended already
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(_line(pid, identity))


def forget_pid(path: Path, pid: int) -> None:
    """Take `pid` out of the pids file; the file goes once it's empty."""
    left = [entry for entry in _read(path) if entry[0] != pid]
    if left:
        path.write_text("".join(_line(*entry) for entry in left), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def kill_recorded(path: Path, *, just_stopped: bool = False) -> KillReport:
    """Kill the tree of every program in the pids file that still runs, wait for it to end, then remove the file.

    A process that isn't the recorded program, or can't be told from it, is left alone. With `just_stopped` (the caller
    has just killed the run's process, so the IDs are fresh), one recorded without an identity is killed too."""
    killed: list[int] = []
    unsure: list[int] = []
    alive: list[int] = []
    for pid, recorded in _read(path):
        with _keep_pid(pid):
            try:
                identity = process_identity(pid)
            except ProcessLookupError:
                continue
            if recorded is None and just_stopped:
                recorded = identity  # noqa: PLW2901 - trusted as it is
            elif recorded is None or identity is None:
                unsure.append(pid)
                continue
            if identity != recorded:
                continue  # the program ended, and another process got its ID
            kill_process_tree(pid)
            (killed if _wait_for_end(pid, identity) else alive).append(pid)
    path.unlink(missing_ok=True)
    return KillReport(tuple(killed), tuple(unsure), tuple(alive))


def _wait_for_end(pid: int, identity: str | None) -> bool:
    deadline = time.monotonic() + KILL_WAIT_SECONDS
    while True:
        try:
            if process_identity(pid) != identity:
                return True
        except ProcessLookupError:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(KILL_POLL_SECONDS)


def _line(pid: int, identity: str | None) -> str:
    return f"{pid} {identity}\n" if identity else f"{pid}\n"


def _read(path: Path) -> list[tuple[int, str | None]]:
    """The file's (process ID, identity) entries. A line that doesn't start with an ID is skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    entries: list[tuple[int, str | None]] = []
    for line in text.splitlines():
        pid, _, identity = line.strip().partition(" ")
        if pid.isdecimal():
            entries.append((int(pid), identity or None))
    return entries
