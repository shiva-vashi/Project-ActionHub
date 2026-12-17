"""Tests for services.files: the input folder's files."""

from pathlib import Path

import pytest

from project_action_hub.services.files import LocalFiles


def test_local_files_find_returns_sorted_relative_files(tmp_path: Path) -> None:
    # Arrange
    (tmp_path / "sub").mkdir()
    for name in ("b.txt", "a.txt", "sub/c.txt", "d.md"):
        (tmp_path / name).write_text("x", encoding="utf-8")

    # Act
    found = LocalFiles(tmp_path).find("**/*.txt")

    # Assert
    assert found == ["a.txt", "b.txt", "sub/c.txt"]


def test_local_files_read_text_outside_root_is_refused(tmp_path: Path) -> None:
    # Arrange
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    files = LocalFiles(root)

    # Act / Assert
    assert files.read_text("a.txt") == "inside"
    with pytest.raises(ValueError, match="outside"):
        files.read_text("../secret.txt")
