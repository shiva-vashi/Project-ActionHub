"""Tests for the HTTP API with FastAPI's TestClient."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from helpers.app import make_app
from project_action_hub import tasks
from project_action_hub.core.exceptions import ConfigError
from project_action_hub.interfaces import api
from project_action_hub.interfaces.http import TRACKING_HEADER

TOKEN = "test-token-123"  # noqa: S105 - a test value


def client(tmp_path: Path, **server: object) -> tuple[TestClient, tasks.App]:
    app = make_app(tmp_path, server=server)
    return TestClient(api.create_app(app)), app


def test_health_needs_no_token_and_echoes_the_tracking_id(tmp_path: Path) -> None:
    # Arrange
    http, _ = client(tmp_path, api_token=TOKEN)

    # Act
    response = http.get("/health", headers={"X-Request-ID": "req-42"})

    # Assert
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers[TRACKING_HEADER] == "req-42"


def test_invalid_tracking_id_is_replaced_by_a_new_one(tmp_path: Path) -> None:
    # Act
    response = client(tmp_path)[0].get("/health", headers={"X-Tracking-ID": "bad id!"})

    # Assert
    assert response.headers[TRACKING_HEADER].startswith("trk-")


def test_token_is_required_when_configured(tmp_path: Path) -> None:
    # Arrange
    http, _ = client(tmp_path, api_token=TOKEN)

    # Act
    missing = http.get("/tasks")
    wrong = http.get("/tasks", headers={"Authorization": "Bearer nope"})
    right = http.get("/tasks", headers={"Authorization": f"Bearer {TOKEN}"})

    # Assert
    assert (missing.status_code, wrong.status_code, right.status_code) == (401, 401, 200)
    assert missing.headers["WWW-Authenticate"] == "Bearer"


def test_unknown_host_header_is_refused(tmp_path: Path) -> None:
    # Act
    response = client(tmp_path)[0].get("/health", headers={"Host": "evil.example"})

    # Assert
    assert response.status_code == 400


def test_tasks_lists_each_task_with_its_input_schema(tmp_path: Path) -> None:
    # Act
    body = client(tmp_path)[0].get("/tasks").json()

    # Assert
    assert [t["name"] for t in body] == ["repo-task", "word-count"]
    assert "pattern" in body[1]["params"]["properties"]


def test_submit_queues_a_run_under_the_request_s_tracking_id(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)

    # Act
    response = http.post(
        "/runs",
        json={"task": "word-count", "params": {"pattern": "a.txt"}, "priority": 3},
        headers={"X-Tracking-ID": "t-1"},
    )

    # Assert
    body = response.json()
    assert response.status_code == 201
    assert (body["status"], body["priority"], body["source"], body["tracking_id"]) == ("queued", 3, "api", "t-1")
    assert app.queue.get(body["run_id"]).params == {"pattern": "a.txt"}


@pytest.mark.parametrize(
    ("body", "status", "error"),
    [
        ({"task": "nope"}, 404, "UnknownTaskError"),
        ({"task": "word-count", "params": {"x": 1}}, 422, "InvalidRequestError"),
        ({"task": "word-count", "scope": "a"}, 422, "InvalidRequestError"),
    ],
)
def test_submit_errors_map_to_status_codes(tmp_path: Path, body: dict[str, object], status: int, error: str) -> None:
    # Act
    response = client(tmp_path)[0].post("/runs", json=body)

    # Assert
    assert response.status_code == status
    assert response.json()["error"] == error
    assert response.json()["tracking_id"] == response.headers[TRACKING_HEADER]


def test_submit_unknown_field_is_refused(tmp_path: Path) -> None:
    assert client(tmp_path)[0].post("/runs", json={"task": "word-count", "surprise": 1}).status_code == 422


def test_reads_cancel_and_priority(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    first = http.post("/runs", json={"task": "word-count"}).json()["run_id"]
    second = http.post("/runs", json={"task": "word-count"}).json()["run_id"]
    tasks.run_here(app, first)

    # Act
    detail = http.get(f"/runs/{first}").json()
    queue = http.get("/runs/queue").json()
    raised = http.patch(f"/runs/{second}", json={"priority": 9}).json()
    finished_priority = http.patch(f"/runs/{first}", json={"priority": 9})
    cancelled = http.post(f"/runs/{second}/cancel").json()
    history = http.get("/runs", params={"status": "cancelled"}).json()
    missing = http.get("/runs/run-missing")

    # Assert
    assert [s["name"] for s in detail["steps"]] == ["find", "count", "write"]
    assert detail["result"] == {"files": 2, "words": 5}
    assert [r["run_id"] for r in queue] == [second]
    assert raised["priority"] == 9
    assert finished_priority.status_code == 409
    assert cancelled["status"] == "cancelled"
    assert [r["run_id"] for r in history] == [second]
    assert missing.status_code == 404


def test_build_refuses_a_remote_host_without_a_token(tmp_path: Path) -> None:
    # Act / Assert
    with pytest.raises(ConfigError, match="APP__SERVER__API_TOKEN"):
        api.build(make_app(tmp_path, server={"host": "0.0.0.0"}))  # noqa: S104 - the case under test


def test_build_remote_host_with_token_listens_on_the_api_port(tmp_path: Path) -> None:
    # Act
    _, host, port = api.build(make_app(tmp_path, server={"host": "0.0.0.0", "api_token": TOKEN}))  # noqa: S104

    # Assert
    assert (host, port) == ("0.0.0.0", 8000)  # noqa: S104
