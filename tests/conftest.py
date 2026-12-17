"""Fixtures shared by every test."""

import pytest

from helpers.app import app_registry
from project_action_hub import tasks


@pytest.fixture(autouse=True)
def sample_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """tasks.REGISTRY holds the app's tasks plus the sample task, so every interface can queue it."""
    monkeypatch.setattr(tasks, "REGISTRY", app_registry())
