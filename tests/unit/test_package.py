"""Tests for the package metadata."""

from importlib.metadata import version

import app_template


def test_version_installed_package_matches_distribution_metadata() -> None:
    # Arrange
    expected = version("app-template")

    # Act
    actual = app_template.__version__

    # Assert
    assert actual == expected
