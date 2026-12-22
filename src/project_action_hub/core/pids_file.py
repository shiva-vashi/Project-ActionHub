"""The pids file a run's process keeps of the programs it started.

A run's process runs a program as a grandchild of the worker. When the run's process ends before it can stop that
program (it was killed, or it crashed), someone else has to: it reads the run's pids file and kills each program's
tree.

    record_pid(pids_file, process.pid)    # the run's process, once the program started
    forget_pid(pids_file, process.pid)    # the run's process, once the program ended
    kill_recorded(pids_file)              # whoever cleans up after the run's process

Each process ID is recorded with the process's identity, and kill_recorded() kills only a process whose identity still
matches. A line of the file is `<pid> <identity>`, or only `<pid>` when the identity couldn't be read, as older versions
wrote it.
"""

import time
from dataclasses import dataclass
from pathlib import Path

from project_action_hub.core.processes import keep_pid, kill_process_tree, process_identity

KILL_WAIT_SECONDS = 5.0  # how long a killed program may take to end
KILL_POLL_SECONDS = 0.02


@dataclass(frozen=True)
class KillReport:
    """What kill_recorded() did, by process ID. A recorded program that had already ended is in none of them."""

    killed: tuple[int, ...] = ()
    unsure: tuple[int, ...] = ()  # left alone: a process has the ID, but nothing tells whether it's the program
    alive: tuple[int, ...] = ()  # still running after the kill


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
        with keep_pid(pid):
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
