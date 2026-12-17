"""Tests for the package metadata."""

from importlib.metadata import version

import project_action_hub


def test_version_installed_package_matches_distribution_metadata() -> None:
    # Arrange
    expected = version("project-action-hub")

    # Act
    actual = project_action_hub.__version__

    # Assert
    assert actual == expected
