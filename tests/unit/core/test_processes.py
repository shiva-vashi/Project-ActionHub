"""Tests for core.pids_file and core.processes: the pids file a run's process keeps, and killing what it records."""

import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from project_action_hub.core import pids_file
from project_action_hub.core.pids_file import KillReport, forget_pid, kill_recorded, record_pid, recorded_pids
from project_action_hub.core.processes import process_identity


def test_record_and_forget_pids_keep_the_file_in_step(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "runs" / "run-1.pids"

    # Act
    missing = recorded_pids(path)
    record_pid(path, 11)
    record_pid(path, 22)
    both = recorded_pids(path)
    forget_pid(path, 11)
    one = recorded_pids(path)
    forget_pid(path, 22)

    # Assert
    assert (missing, both, one) == ([], [11, 22], [22])
    assert not path.exists()


def test_recorded_pids_skips_lines_that_are_not_pids(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    path.write_text("12\n\nhalf-written\n34 win:99\n", encoding="utf-8")

    # Act
    pids = recorded_pids(path)

    # Assert
    assert pids == [12, 34]


def test_forget_pid_without_a_file_does_nothing(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "run.pids"

    # Act
    forget_pid(path, 5)

    # Assert
    assert not path.exists()


@dataclass
class FakeSystem:
    """The processes that run, by ID: each one's identity, or None when it can't be read. A kill ends one, unless it's
    in `unkillable`."""

    running: dict[int, str | None]
    unkillable: set[int] = field(default_factory=set)
    killed: list[int] = field(default_factory=list)

    def identity(self, pid: int) -> str | None:
        if pid not in self.running:
            raise ProcessLookupError(pid)
        return self.running[pid]

    def kill(self, pid: int) -> None:
        self.killed.append(pid)
        if pid not in self.unkillable:
            del self.running[pid]


def fake_system(monkeypatch: pytest.MonkeyPatch, running: dict[int, str | None]) -> FakeSystem:
    system = FakeSystem(running)
    monkeypatch.setattr(pids_file, "process_identity", system.identity)
    monkeypatch.setattr(pids_file, "kill_process_tree", system.kill)
    monkeypatch.setattr(pids_file, "KILL_WAIT_SECONDS", 0.05)
    return system


def test_kill_recorded_kills_each_tree_then_removes_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    system = fake_system(monkeypatch, {11: "a", 22: "b"})
    record_pid(path, 11)
    record_pid(path, 22)

    # Act
    report = kill_recorded(path)
    again = kill_recorded(path)

    # Assert
    assert (report, again) == (KillReport(killed=(11, 22)), KillReport())
    assert system.killed == [11, 22]
    assert not path.exists()


def test_kill_recorded_leaves_a_process_that_reused_the_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: 11 has ended and its ID went to another process; 22 has ended; 33 is still the program
    path = tmp_path / "run.pids"
    system = fake_system(monkeypatch, {11: "program-1", 22: "program-2", 33: "program-3"})
    for pid in (11, 22, 33):
        record_pid(path, pid)
    system.running = {11: "unrelated", 33: "program-3"}

    # Act
    report = kill_recorded(path)

    # Assert
    assert report == KillReport(killed=(33,))
    assert system.running == {11: "unrelated"}
    assert not path.exists()


@pytest.mark.parametrize(
    ("line", "identity"), [("11\n", "a"), ("11\n", None), ("11 a\n", None)], ids=["old_format", "neither", "unreadable"]
)
def test_kill_recorded_leaves_a_process_it_cant_tell_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, identity: str | None
) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    path.write_text(line, encoding="utf-8")
    system = fake_system(monkeypatch, {11: identity})

    # Act
    report = kill_recorded(path)

    # Assert
    assert report == KillReport(unsure=(11,))
    assert system.killed == []
    assert not path.exists()


def test_kill_recorded_old_format_of_an_ended_program_is_nothing_to_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    path.write_text("11\n", encoding="utf-8")
    fake_system(monkeypatch, {})

    # Act / Assert
    assert kill_recorded(path) == KillReport()


@pytest.mark.parametrize(
    ("line", "running", "report"),
    [
        ("11\n", "a", KillReport(killed=(11,))),
        ("11\n", None, KillReport(killed=(11,))),
        ("11 a\n", "unrelated", KillReport()),
        ("11 a\n", None, KillReport(unsure=(11,))),
    ],
    ids=["old_format", "no_identity_here", "reused", "unreadable"],
)
def test_kill_recorded_just_stopped_trusts_an_id_without_an_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, running: str | None, report: KillReport
) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    path.write_text(line, encoding="utf-8")
    fake_system(monkeypatch, {11: running})

    # Act / Assert
    assert kill_recorded(path, just_stopped=True) == report


def test_kill_recorded_reports_a_program_that_wont_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    system = fake_system(monkeypatch, {11: "a"})
    system.unkillable.add(11)
    record_pid(path, 11)

    # Act / Assert
    assert kill_recorded(path) == KillReport(alive=(11,))


def test_forget_pid_keeps_the_others_identities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    fake_system(monkeypatch, {11: "a", 22: "b"})
    record_pid(path, 11)
    record_pid(path, 22)

    # Act
    forget_pid(path, 11)

    # Assert
    assert path.read_text(encoding="utf-8") == "22 b\n"


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="no process creation time on this platform")
def test_process_identity_is_the_same_each_time_and_differs_between_processes() -> None:
    # Arrange
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)

    # Act
    own, again, childs = process_identity(os.getpid()), process_identity(os.getpid()), process_identity(child.pid)
    child.communicate(b"\n")

    # Assert: the child has ended, though this process still has a handle on it
    assert own is not None
    assert own == again != childs
    with pytest.raises(ProcessLookupError):
        process_identity(child.pid)
