"""Tests for remove_old_outputs: it deletes the folders of gone runs, and nothing else in the user's output folder."""

import os
import subprocess
from collections.abc import Collection
from pathlib import Path

import pytest

from helpers.clock import FakeClock
from project_action_hub.core.logging import is_run_id, new_run_id
from project_action_hub.core.tasking.outputs import remove_old_outputs

NOW = 1_800_000_000.0
CUTOFF = NOW - 30 * 86400
OLD = CUTOFF - 1
RUN = "run-20260101-101500-0a1b2c3d"


def none_stored(_: Collection[str]) -> set[str]:
    return set()


def aged(path: Path, when: float = OLD) -> Path:
    os.utime(path, (when, when))
    return path


def run_folder(output_dir: Path, name: str = RUN, when: float = OLD) -> Path:
    """A run's folder with its output, all last changed at `when`."""
    folder = output_dir / name
    folder.mkdir(parents=True)
    for file in ("stdout.txt", "stderr.txt"):
        (folder / file).write_text("output", encoding="utf-8")
        aged(folder / file, when)
    return aged(folder, when)


def link_folder(link: Path, target: Path, kind: str) -> None:
    """`link` as a symlink or a junction to the folder `target`; skips the test where the system can't make one."""
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("only Windows has junctions")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)  # noqa: S603, S607
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("this user can't create symlinks")


def test_is_run_id_is_exact() -> None:
    assert is_run_id(new_run_id(FakeClock().now()))
    assert not any(is_run_id(text) for text in ("", f"{RUN}\n", f" {RUN}", f"{RUN}/x"))


def test_remove_old_outputs_deletes_the_folder_of_a_gone_run_with_everything_in_it(tmp_path: Path) -> None:
    # Arrange
    folder = run_folder(tmp_path)
    inner = folder / "charts"
    inner.mkdir()
    aged(inner)
    aged(folder)

    # Act
    removed = remove_old_outputs(tmp_path, CUTOFF, none_stored)

    # Assert
    assert removed == 1
    assert not folder.exists()


@pytest.mark.parametrize(
    "name",
    [
        "reports",
        "run-old",
        f"{RUN}-copy",
        f"my-{RUN}",
        RUN.replace("0a1b2c3d", "0A1B2C3D"),
        RUN.replace("0a1b2c3d", "0a1b2c3"),
        RUN.replace("run-2026", "run-٢٠٢٦"),
    ],
)
def test_remove_old_outputs_keeps_folders_with_any_other_name(tmp_path: Path, name: str) -> None:
    # Arrange
    folder = run_folder(tmp_path, name)

    # Act / Assert
    assert remove_old_outputs(tmp_path, CUTOFF, none_stored) == 0
    assert (folder / "stdout.txt").exists()


def test_remove_old_outputs_keeps_stored_runs_deeper_folders_and_files(tmp_path: Path) -> None:
    # Arrange
    stored = run_folder(tmp_path)
    deeper = run_folder(tmp_path / "mine")
    file = tmp_path / RUN.replace("0a1b2c3d", "ffffffff")
    file.write_text("a file with a run's name", encoding="utf-8")
    aged(file)

    # Act
    removed = remove_old_outputs(tmp_path, CUTOFF, set)

    # Assert
    assert removed == 0
    assert all(path.exists() for path in (stored, deeper, file))


@pytest.mark.parametrize("touched", ["folder", "file", "inner_file"])
def test_remove_old_outputs_keeps_a_folder_with_a_recent_change_anywhere_in_it(tmp_path: Path, touched: str) -> None:
    # Arrange
    folder = run_folder(tmp_path)
    inner = folder / "charts"
    inner.mkdir()
    note = inner / "note.txt"
    note.write_text("x", encoding="utf-8")
    for path in (note, inner, folder):
        aged(path)
    aged({"folder": folder, "file": folder / "stdout.txt", "inner_file": note}[touched], CUTOFF)

    # Act / Assert
    assert remove_old_outputs(tmp_path, CUTOFF, none_stored) == 0
    assert note.exists()


@pytest.mark.parametrize("kind", ["symlink", "junction"])
def test_remove_old_outputs_never_follows_a_link(tmp_path: Path, kind: str) -> None:
    # Arrange: one link has a run's name; another is inside a real run's folder
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("mine", encoding="utf-8")
    for path in (outside / "keep.txt", outside):
        aged(path)
    output_dir = tmp_path / "output"
    folder = run_folder(output_dir)
    named_like_a_run = output_dir / RUN.replace("0a1b2c3d", "ffffffff")
    link_folder(named_like_a_run, outside, kind)
    link_folder(folder / "link", outside, kind)
    aged(folder)

    # Act: a cutoff in the future, so the new links' own age doesn't keep the folder
    removed = remove_old_outputs(output_dir, 2**33, none_stored)

    # Assert
    assert removed == 1
    assert not folder.exists()
    assert named_like_a_run.exists()
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "mine"


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to delete a file in use")
def test_remove_old_outputs_tries_a_folder_in_use_again_next_time(tmp_path: Path) -> None:
    # Arrange
    folder = run_folder(tmp_path)

    # Act
    with (folder / "stdout.txt").open("rb"):
        in_use = remove_old_outputs(tmp_path, CUTOFF, none_stored)
        left = (folder / "stdout.txt").exists()
    afterwards = remove_old_outputs(tmp_path, CUTOFF, none_stored)

    # Assert
    assert (in_use, left, afterwards) == (0, True, 1)
    assert not folder.exists()


def test_remove_old_outputs_without_the_folder_does_nothing(tmp_path: Path) -> None:
    assert remove_old_outputs(tmp_path / "missing", CUTOFF, none_stored) == 0
