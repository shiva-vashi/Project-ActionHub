"""Fixtures shared by every test."""

import pytest

from helpers.app import app_registry, use_registry


@pytest.fixture(autouse=True)
def sample_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """tasks.REGISTRY holds the app's tasks plus the sample task, so every interface can queue it."""
    use_registry(monkeypatch, app_registry())
