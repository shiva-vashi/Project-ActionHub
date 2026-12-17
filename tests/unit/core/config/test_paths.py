"""Tests for resolving and checking the runtime folders."""

from pathlib import Path

import pytest

from project_action_hub.core.config import PathsSettings, ensure_folders, resolve_paths
from project_action_hub.core.exceptions import ConfigError


def settings(root: str = ".", **folders: str) -> PathsSettings:
    values = {"metadata_dir": "meta", "input_dir": "in", "output_dir": "out", "logs_dir": "logs", **folders}
    return PathsSettings(root=root, **values)


def test_resolve_paths_relative_root_is_resolved_from_project_dir(tmp_path: Path) -> None:
    # Act
    paths = resolve_paths(settings(root="var"), tmp_path)

    # Assert
    assert paths.root == (tmp_path / "var").resolve()
    assert paths.metadata_dir == (tmp_path / "var" / "meta").resolve()
    assert paths.logs_dir == (tmp_path / "var" / "logs").resolve()


def test_resolve_paths_absolute_folder_is_kept(tmp_path: Path) -> None:
    # Arrange
    elsewhere = tmp_path / "elsewhere" / "output"

    # Act
    paths = resolve_paths(settings(output_dir=str(elsewhere)), tmp_path / "project")

    # Assert
    assert paths.output_dir == elsewhere.resolve()
    assert paths.input_dir == (tmp_path / "project" / "in").resolve()


def test_folders_lists_every_runtime_folder_except_root(tmp_path: Path) -> None:
    # Arrange
    paths = resolve_paths(settings(), tmp_path)

    # Act
    names = [name for name, _ in paths.folders()]

    # Assert
    assert names == ["metadata_dir", "input_dir", "output_dir", "logs_dir"]


def test_ensure_folders_missing_folders_are_created(tmp_path: Path) -> None:
    # Arrange
    paths = resolve_paths(settings(), tmp_path)

    # Act
    ensure_folders(paths)

    # Assert
    assert all(folder.is_dir() for _, folder in paths.folders())
    assert all(not list(folder.iterdir()) for _, folder in paths.folders())  # the write probe is removed


def test_ensure_folders_file_in_the_way_raises_config_error_naming_setting(tmp_path: Path) -> None:
    # Arrange
    (tmp_path / "out").write_text("not a folder", encoding="utf-8")
    paths = resolve_paths(settings(), tmp_path)

    # Act / Assert
    with pytest.raises(ConfigError, match=r"paths.output_dir \(.*out\) can't be created or written"):
        ensure_folders(paths)
