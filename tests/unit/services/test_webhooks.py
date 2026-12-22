"""Tests for the webhook transport, against a server on this machine: nothing leaves it."""

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from project_action_hub.services.webhooks import HttpWebhookSender, WebhookError

SECRET_PATH = "/hook/made-up-token"  # noqa: S105 - not a real one


class Receiver(HTTPServer):
    """Answers `status` to every request, with a redirect target, and keeps what it got."""

    status = 204

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests: list[tuple[str, str, str | None, Any]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}{SECRET_PATH}"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        receiver = self.server
        assert isinstance(receiver, Receiver)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        receiver.requests.append((self.command, self.path, self.headers["User-Agent"], body))
        self.send_response(receiver.status)
        self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST  # noqa: N815 - what a followed redirect would send

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output clean."""


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "*")


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    with Receiver() as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def test_post_sends_the_message_as_json(receiver: Receiver) -> None:
    # Act
    HttpWebhookSender(5).post(receiver.url, {"text": "héllo"})

    # Assert
    assert receiver.requests == [("POST", SECRET_PATH, "ActionHub-alerts/1.0", {"text": "héllo"})]


@pytest.mark.parametrize("status", [302, 307, 404, 429, 500])
def test_post_any_answer_but_success_raises_without_following_or_the_url(receiver: Receiver, status: int) -> None:
    # Arrange
    receiver.status = status

    # Act
    with pytest.raises(WebhookError) as caught:
        HttpWebhookSender(5).post(receiver.url, {})

    # Assert: one request, so a redirect wasn't followed
    assert str(caught.value) == f"the service answered HTTP {status}"
    assert len(receiver.requests) == 1


def test_post_service_that_never_answers_times_out() -> None:
    # Arrange: a listener that accepts connections and says nothing
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"http://127.0.0.1:{silent.getsockname()[1]}{SECRET_PATH}"

        # Act / Assert
        with pytest.raises(WebhookError, match=r"^the service didn't answer in time$"):
            HttpWebhookSender(0.1).post(url, {})


@pytest.mark.parametrize("url", ["http://127.0.0.1:1/made-up-token", "http://127.0.0.1/made-up token", "made-up-token"])
def test_post_unreachable_or_unusable_url_raises_without_the_url(url: str) -> None:
    # Act
    with pytest.raises(WebhookError) as caught:
        HttpWebhookSender(5).post(url, {})

    # Assert: neither the text nor a chained error, which a logged stack trace would show
    assert "made-up" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
