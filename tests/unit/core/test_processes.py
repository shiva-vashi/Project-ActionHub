"""Tests for core.processes: the pids file a run's process keeps, and killing what it records."""

from pathlib import Path

import pytest

from project_action_hub.core import processes
from project_action_hub.core.processes import forget_pid, kill_recorded, record_pid, recorded_pids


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
    path.write_text("12\n\nhalf-written\n34\n", encoding="utf-8")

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


def test_kill_recorded_kills_each_tree_then_removes_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    path = tmp_path / "run.pids"
    record_pid(path, 11)
    record_pid(path, 22)
    killed: list[int] = []
    monkeypatch.setattr(processes, "kill_process_tree", killed.append)

    # Act
    count = kill_recorded(path)
    again = kill_recorded(path)

    # Assert
    assert (count, again) == (2, 0)
    assert killed == [11, 22]
    assert not path.exists()
