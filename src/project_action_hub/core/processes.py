"""Killing a process together with every process it started, and telling a process from another that got its ID.

The system reuses process IDs, so a process is known by its identity, which holds the time it was created
(process_identity). On POSIX kill_process_tree() needs a process that leads its own group (start_new_session=True), and
kills that group whole. core.pids_file uses both to clean up the programs a run left running.
"""

import contextlib
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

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
    def keep_pid(pid: int) -> Iterator[None]:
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
    def keep_pid(pid: int) -> Iterator[None]:  # noqa: ARG001 - nothing holds an ID here; the check is just before the kill
        yield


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
