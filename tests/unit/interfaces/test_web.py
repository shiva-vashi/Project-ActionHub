"""Tests for the web UI with FastAPI's TestClient."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from helpers.app import make_app
from project_action_hub import tasks
from project_action_hub.core.exceptions import ConfigError
from project_action_hub.core.logging import LogContext
from project_action_hub.interfaces import web

SAME_SITE = {"Origin": "http://testserver"}


def client(tmp_path: Path) -> tuple[TestClient, tasks.App]:
    app = make_app(tmp_path)
    return TestClient(web.create_app(app), follow_redirects=False), app


def test_index_shows_the_queue_and_the_form(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    run = app.queue.submit("word-count", ctx=LogContext.start())

    # Act
    response = http.get("/")

    # Assert
    assert response.status_code == 200
    assert run.run_id in response.text
    assert '<option value="word-count">' in response.text


def test_submit_form_queues_and_redirects_to_the_run(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)

    # Act
    response = http.post(
        "/runs",
        data={"task": "word-count", "params": '{"pattern": "a.txt"}', "priority": "5", "dry_run": "true"},
        headers=SAME_SITE,
    )

    # Assert
    assert response.status_code == 303
    run_id = response.headers["location"].rsplit("/", 1)[1]
    record = app.queue.get(run_id)
    assert (record.priority, record.dry_run, record.source, record.params) == (5, True, "web", {"pattern": "a.txt"})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"task": "word-count", "params": "{bad"}, "Inputs aren&#39;t JSON"),
        ({"task": "word-count", "params": "[1]"}, "must be a JSON object"),
        ({"task": "word-count", "priority": "high"}, "isn&#39;t a whole number"),
        ({"task": "word-count", "params": '{"x": 1}'}, "Invalid inputs for word-count"),
    ],
)
def test_submit_form_bad_input_shows_an_error_page(tmp_path: Path, data: dict[str, str], message: str) -> None:
    # Act
    response = client(tmp_path)[0].post("/runs", data=data, headers=SAME_SITE)

    # Assert
    assert response.status_code == 422
    assert message in response.text


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}, {"Referer": "https://evil.example/x"}])
def test_post_from_another_site_is_refused(tmp_path: Path, headers: dict[str, str]) -> None:
    # Act
    response = client(tmp_path)[0].post("/runs", data={"task": "word-count"}, headers=headers)

    # Assert
    assert response.status_code == 403


def test_run_page_cancel_and_priority(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    done = app.queue.submit("word-count", ctx=LogContext.start())
    tasks.run_here(app, done.run_id)
    waiting = app.queue.submit("word-count", ctx=LogContext.start())

    # Act
    page = http.get(f"/runs/{done.run_id}")
    priority = http.post(
        f"/runs/{waiting.run_id}/priority", data={"priority": "8"}, headers={"Referer": "http://localhost/"}
    )
    cancel = http.post(f"/runs/{waiting.run_id}/cancel", headers=SAME_SITE)
    again = http.post(f"/runs/{waiting.run_id}/cancel", headers=SAME_SITE)
    missing = http.get("/runs/run-missing")

    # Assert
    assert page.status_code == 200
    assert "write" in page.text
    assert "&#34;words&#34;: 5" in page.text
    assert (priority.status_code, cancel.status_code) == (303, 303)
    assert app.queue.get(waiting.run_id).priority == 8
    assert app.queue.get(waiting.run_id).status == "cancelled"
    assert again.status_code == 409
    assert missing.status_code == 404


def test_build_listens_on_loopback_only(tmp_path: Path) -> None:
    # Arrange
    local = make_app(tmp_path / "a")
    remote = make_app(tmp_path / "b", server={"host": "10.0.0.5"})

    # Act
    _, host, port = web.build(local)

    # Assert
    assert (host, port) == ("127.0.0.1", 8001)
    with pytest.raises(ConfigError, match="only listens on this machine"):
        web.build(remote)
