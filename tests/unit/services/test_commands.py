"""Tests for services.commands: running a program without a shell, watching it, and stopping it."""

import dataclasses
import os
import sys
import time
from pathlib import Path

import pytest

from project_action_hub.core.processes import record_pid, recorded_pids
from project_action_hub.services.commands import Command, ProcessRunner, ProgramNotFoundError, find_program


def python_command(tmp_path: Path, code: str) -> Command:
    return Command(
        argv=[sys.executable, "-c", code],
        cwd=tmp_path,
        env={**os.environ, "GREETING": "hi"},
        stdout=tmp_path / "out.txt",
        stderr=tmp_path / "err.txt",
    )


def test_run_writes_output_files_and_returns_the_exit_code(tmp_path: Path) -> None:
    # Arrange
    code = "import os, sys; print(os.getcwd(), os.environ['GREETING']); print('bad', file=sys.stderr); sys.exit(3)"
    command = python_command(tmp_path, code)

    # Act
    result = ProcessRunner(poll_seconds=0.01).run(command, lambda: None)

    # Assert
    assert (result.exit_code, result.stopped) == (3, None)
    assert command.stdout.read_text(encoding="utf-8").strip() == f"{tmp_path} hi"
    assert command.stderr.read_text(encoding="utf-8").strip() == "bad"


def test_run_stops_the_program_when_watch_gives_a_reason(tmp_path: Path) -> None:
    # Arrange
    command = python_command(tmp_path, "import time; time.sleep(60)")
    calls: list[float] = []

    def watch() -> str | None:
        calls.append(time.monotonic())
        return "cancelled" if len(calls) >= 3 else None

    # Act
    started = time.monotonic()
    result = ProcessRunner(poll_seconds=0.01).run(command, watch)

    # Assert
    assert result.stopped == "cancelled"
    assert result.exit_code != 0
    assert time.monotonic() - started < 30


def test_run_program_missing_from_path_raises(tmp_path: Path) -> None:
    # Arrange
    command = Command(
        argv=["no-such-program-xyz"],
        cwd=tmp_path,
        env={"PATH": str(tmp_path)},
        stdout=tmp_path / "out.txt",
        stderr=tmp_path / "err.txt",
    )

    # Act / Assert
    with pytest.raises(ProgramNotFoundError, match="no-such-program-xyz"):
        ProcessRunner().run(command, lambda: None)


def test_find_program_keeps_a_path_and_searches_path_for_a_name() -> None:
    # Arrange
    folder = str(Path(sys.executable).parent)
    name = Path(sys.executable).stem

    # Act
    as_given = find_program(sys.executable, {})
    found = find_program(name, {"PATH": folder})

    # Assert
    assert as_given == sys.executable
    assert Path(found).parent == Path(folder)


@pytest.mark.skipif(os.name != "nt", reason="Windows ignores the case of variable names")
def test_find_program_reads_path_in_any_case_on_windows() -> None:
    # Arrange
    folder = Path(sys.executable).parent

    # Act
    found = find_program(Path(sys.executable).stem, {"Path": str(folder)})

    # Assert
    assert Path(found).parent == folder


def test_find_program_without_a_path_doesnt_search_the_hubs_own(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent))

    # Act / Assert
    with pytest.raises(ProgramNotFoundError):
        find_program(Path(sys.executable).stem, {})


def test_run_keeps_the_program_pid_in_the_pid_file_while_it_runs(tmp_path: Path) -> None:
    # Arrange
    pid_file = tmp_path / "locks" / "run.pids"
    command = dataclasses.replace(python_command(tmp_path, "import time; time.sleep(0.3)"), pid_file=pid_file)
    seen: list[list[int]] = []

    def watch() -> str | None:
        seen.append(recorded_pids(pid_file))
        return None

    # Act
    result = ProcessRunner(poll_seconds=0.01).run(command, watch)

    # Assert: one pid recorded the whole time it ran, gone once it ended
    assert result.exit_code == 0
    assert seen
    assert all(len(pids) == 1 and pids == seen[0] for pids in seen)
    assert not pid_file.exists()


def test_run_forgets_only_its_own_pid(tmp_path: Path) -> None:
    # Arrange: another program of the same run is recorded already
    pid_file = tmp_path / "run.pids"
    record_pid(pid_file, 1)
    command = dataclasses.replace(python_command(tmp_path, "pass"), pid_file=pid_file)

    # Act
    ProcessRunner(poll_seconds=0.01).run(command, lambda: None)

    # Assert
    assert recorded_pids(pid_file) == [1]
