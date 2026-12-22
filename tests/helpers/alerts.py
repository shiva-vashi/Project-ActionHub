"""Alert settings with made-up webhook URLs, and a sender that records messages instead of posting them."""

import threading
from collections.abc import Mapping
from typing import Any

from project_action_hub.services.webhooks import WebhookError

# The part of each URL that works like a password: no output may ever hold it.
SECRET = "made-up-token"  # noqa: S105 - not a real one
DISCORD_URL = f"https://discord.com/api/webhooks/123/{SECRET}"
SLACK_SECRET = "madeUpToken"  # noqa: S105 - not a real one
SLACK_URL = f"https://hooks.slack.com/services/T0/B0/{SLACK_SECRET}"


def alerts_environ(*services: str, **settings: object) -> dict[str, str]:
    """APP__ variables that turn the services on, with any other alerts settings."""
    urls = {"discord": DISCORD_URL, "slack": SLACK_URL}
    environ = {f"APP__ALERTS__{name.upper()}": str(value).lower() for name, value in settings.items()}
    for service in services:
        environ[f"APP__ALERTS__{service.upper()}__ENABLED"] = "true"
        environ[f"APP__ALERTS__{service.upper()}__WEBHOOK_URL"] = urls[service]
    return environ


class FakeSender:
    """Records each (url, message). While `error` is set, posting fails with it."""

    def __init__(self, error: str = "") -> None:
        self.error = error
        self.posts: list[tuple[str, Mapping[str, Any]]] = []
        self._lock = threading.Lock()

    def post(self, url: str, message: Mapping[str, Any]) -> None:
        with self._lock:
            self.posts.append((url, message))
        if self.error:
            raise WebhookError(self.error)

    @property
    def urls(self) -> list[str]:
        return [url for url, _ in self.posts]
