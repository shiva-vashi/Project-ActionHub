"""Killing a process together with every process it started, and the pids file a run's process keeps of the programs
it started.

A run's process runs a program as a grandchild of the worker. When the worker has to stop the run by force (its
timeout, or a cancel past its grace period), the run's process is killed before it can stop that program, so the
worker reads the run's pids file and kills each program's tree itself:

    record_pid(pids_file, process.pid)    # the run's process, once the program started
    forget_pid(pids_file, process.pid)    # the run's process, once the program ended
    kill_recorded(pids_file)              # the worker, after killing the run's process

On POSIX a recorded program must lead its own process group (start_new_session=True), which is killed whole.
"""

import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path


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
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [int(line) for line in text.split() if line.isdigit()]


def record_pid(path: Path, pid: int) -> None:
    """Add `pid` to the pids file, creating it when needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(f"{pid}\n")


def forget_pid(path: Path, pid: int) -> None:
    """Take `pid` out of the pids file; the file goes once it's empty."""
    left = [other for other in recorded_pids(path) if other != pid]
    if left:
        path.write_text("".join(f"{other}\n" for other in left), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def kill_recorded(path: Path) -> int:
    """Kill the tree of every process in the pids file, then remove the file. Returns how many were recorded."""
    pids = recorded_pids(path)
    for pid in pids:
        kill_process_tree(pid)
    path.unlink(missing_ok=True)
    return len(pids)
