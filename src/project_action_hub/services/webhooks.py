"""Webhooks: post a JSON message to a URL that is itself a secret.

A failure is a WebhookError whose text says what went wrong and never holds the URL, so it can be logged or shown.
Which URLs are allowed is the config's job (core.config.models.WebhookSettings): this posts to the one it's given, and
to no other, since redirects aren't followed.
"""

import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from project_action_hub.core.exceptions import AppError

USER_AGENT = "ActionHub-alerts/1.0"  # Discord refuses Python's default one


class WebhookError(AppError):
    """The message wasn't accepted, or nothing tells whether it was."""


class WebhookSender(Protocol):
    def post(self, url: str, message: Mapping[str, Any]) -> None:
        """Post `message` as JSON. Raises WebhookError unless the service accepted it."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Refuse: the redirect's own status is then raised as an HTTPError."""


@dataclass(frozen=True)
class HttpWebhookSender:
    timeout_seconds: float

    def post(self, url: str, message: Mapping[str, Any]) -> None:
        try:
            request = urllib.request.Request(  # noqa: S310 - the config allows only https on known hosts
                url,
                data=json.dumps(message).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                method="POST",
            )
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=self.timeout_seconds):
                return  # any answer but 2xx raises
        except Exception as exc:  # whatever it is, its own text may hold the URL
            reason = describe(exc)
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
        raise WebhookError(reason)


def describe(exc: Exception) -> str:
    """What went wrong, from the error's kind alone."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"the service answered HTTP {exc.code}"
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, TimeoutError):
        return "the service didn't answer in time"
    return f"the service couldn't be reached ({type(cause).__name__})"
