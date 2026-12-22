"""Tests for the HTTP API with FastAPI's TestClient."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from helpers.app import dead_run, make_app, running_worker, write_output
from helpers.engine import build_registry
from helpers.repos import onboard_tool_repo
from project_action_hub import tasks
from project_action_hub.core.exceptions import ConfigError
from project_action_hub.core.logging import LogContext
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
    assert [t["name"] for t in body] == ["greet"]
    assert "name" in body[0]["params"]["properties"]


def test_submit_queues_a_run_under_the_request_s_tracking_id(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)

    # Act
    response = http.post(
        "/runs",
        json={"task": "greet", "params": {"name": "Ada"}, "priority": 3},
        headers={"X-Tracking-ID": "t-1"},
    )

    # Assert
    body = response.json()
    assert response.status_code == 201
    assert (body["status"], body["priority"], body["source"], body["tracking_id"]) == ("queued", 3, "api", "t-1")
    assert app.queue.get(body["run_id"]).params == {"name": "Ada"}


@pytest.mark.parametrize(
    ("body", "status", "error"),
    [
        ({"task": "nope"}, 404, "UnknownTaskError"),
        ({"task": "greet", "params": {"x": 1}}, 422, "InvalidRequestError"),
        ({"task": "greet", "scope": "a"}, 422, "InvalidRequestError"),
    ],
)
def test_submit_errors_map_to_status_codes(tmp_path: Path, body: dict[str, object], status: int, error: str) -> None:
    # Act
    response = client(tmp_path)[0].post("/runs", json=body)

    # Assert
    assert response.status_code == status
    assert response.json()["error"] == error
    assert response.json()["tracking_id"] == response.headers[TRACKING_HEADER]


def test_submit_invalid_scope_name_is_bad_input(tmp_path: Path) -> None:
    # Arrange
    http = TestClient(api.create_app(make_app(tmp_path, registry=build_registry())))

    # Act
    response = http.post("/runs", json={"task": "per-scope", "scope": "Bad Scope"})

    # Assert
    assert (response.status_code, response.json()["error"]) == (422, "ConfigError")


def test_submit_refuses_the_internal_repo_task_by_name(tmp_path: Path) -> None:
    # Act
    response = client(tmp_path)[0].post("/runs", json={"task": "repo-task", "params": {"repo": "x", "task": "y"}})

    # Assert
    assert response.status_code == 422
    assert "repo-task can't be queued by name" in response.json()["detail"]


def test_submit_unknown_field_is_refused(tmp_path: Path) -> None:
    assert client(tmp_path)[0].post("/runs", json={"task": "greet", "surprise": 1}).status_code == 422


def test_reads_cancel_and_priority(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    first = http.post("/runs", json={"task": "greet"}).json()["run_id"]
    second = http.post("/runs", json={"task": "greet"}).json()["run_id"]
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
    assert [s["name"] for s in detail["steps"]] == ["write"]
    assert detail["result"] == {"greeting": "hello world"}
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


# Repositories


def repo_client(tmp_path: Path) -> tuple[TestClient, tasks.App]:
    """A client whose app has the tool repository onboarded."""
    onboard_tool_repo(tmp_path, timeout_seconds=600, retry={"safe": True, "max_attempts": 2})
    return client(tmp_path)


def test_repos_lists_each_repository_with_its_tasks_and_input_schemas(tmp_path: Path) -> None:
    # Arrange
    http, _ = repo_client(tmp_path)

    # Act
    repos = http.get("/repos").json()
    one = http.get("/repos/Tool-Repo").json()

    # Assert
    assert [(r["name"], r["ok"], r["problems"]) for r in repos] == [("Tool-Repo", True, [])]
    assert one == repos[0]
    make = one["tasks"][0]
    assert (make["name"], make["exclusive"], make["supports_dry_run"]) == ("make", True, True)
    assert make["inputs"]["required"] == ["count"]
    assert [(task["timeout_seconds"], task["retry"]) for task in one["tasks"]] == [
        (600, {"safe": True, "max_attempts": 2}),
        (None, {"safe": False, "max_attempts": None}),
    ]


def test_reload_reads_the_repositories_again(tmp_path: Path) -> None:
    # Arrange
    http, _ = client(tmp_path)
    onboard_tool_repo(tmp_path)

    # Act
    body = http.post("/repos/reload").json()

    # Assert
    assert [r["name"] for r in body["repos"]] == ["Tool-Repo"]
    assert body["loaded_at"]


def test_queue_repo_task_queues_a_run_and_its_progress_is_readable(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)

    # Act
    queued = http.post("/repos/Tool-Repo/tasks/make", json={"inputs": {"count": 1}, "priority": 4, "dry_run": True})
    run_id = queued.json()["run_id"]
    before = http.get(f"/runs/{run_id}").json()
    tasks.run_here(app, run_id)
    after = http.get(f"/runs/{run_id}").json()

    # Assert
    body = queued.json()
    assert queued.status_code == 201
    assert (body["task"], body["priority"], body["dry_run"], body["source"]) == ("repo-task", 4, True, "api")
    assert body["params"] == {"repo": "Tool-Repo", "task": "make", "inputs": {"count": 1}}
    assert before["progress"] is None
    assert after["status"] == "succeeded"
    assert (after["progress"]["outcome"], after["progress"]["done"]) == ("succeeded", 1)
    assert [item["item_id"] for item in after["progress"]["items"]] == ["item-0"]


def test_non_repo_run_has_no_progress(tmp_path: Path) -> None:
    # Arrange
    http, _ = client(tmp_path)
    run_id = http.post("/runs", json={"task": "greet"}).json()["run_id"]

    # Act
    body = http.get(f"/runs/{run_id}").json()

    # Assert
    assert body["progress"] is None


@pytest.mark.parametrize(
    ("path", "body", "status", "error"),
    [
        ("/repos/Nope/tasks/make", {"inputs": {"count": 1}}, 404, "RepoNotFoundError"),
        ("/repos/Tool-Repo/tasks/nope", {}, 404, "UnknownTaskError"),
        ("/repos/Tool-Repo/tasks/make", {"inputs": {}}, 422, "InvalidRequestError"),
        ("/repos/Tool-Repo/tasks/hello", {"dry_run": True}, 422, "InvalidRequestError"),
        ("/repos/Tool-Repo/tasks/make", {"surprise": 1}, 422, None),
    ],
)
def test_queue_repo_task_errors_map_to_status_codes(
    tmp_path: Path, path: str, body: dict[str, object], status: int, error: str | None
) -> None:
    # Arrange
    http, app = repo_client(tmp_path)

    # Act
    response = http.post(path, json=body)

    # Assert
    assert response.status_code == status
    if error is not None:
        assert response.json()["error"] == error
    assert app.queue.queued() == []


def test_repos_without_a_contract_folder_are_unavailable(tmp_path: Path) -> None:
    # Act
    response = client(tmp_path)[0].get("/repos")

    # Assert
    assert response.status_code == 503
    assert response.json()["error"] == "RepoCatalogError"


def test_repos_need_the_token_when_configured(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    http, _ = client(tmp_path, api_token=TOKEN)

    # Act
    refused = http.get("/repos")
    allowed = http.get("/repos", headers={"Authorization": f"Bearer {TOKEN}"})

    # Assert
    assert refused.status_code == 401
    assert allowed.status_code == 200


# A repository run's output


def test_output_is_served_as_plain_text(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = http.post("/repos/Tool-Repo/tasks/make", json={"inputs": {"count": 1}}).json()["run_id"]
    write_output(app, run_id, stdout="<b>é✓</b>\n".encode(), stderr=b"bad \xff byte")

    # Act
    stdout = http.get(f"/runs/{run_id}/output/stdout")
    stderr = http.get(f"/runs/{run_id}/output/stderr")

    # Assert
    assert stdout.status_code == 200
    assert stdout.headers["content-type"] == "text/plain; charset=utf-8"
    assert stdout.headers["x-content-type-options"] == "nosniff"
    assert (stdout.text, stderr.text) == ("<b>é✓</b>\n", "bad \ufffd byte")


def test_output_needs_the_token_when_configured(tmp_path: Path) -> None:
    # Arrange
    onboard_tool_repo(tmp_path)
    http, app = client(tmp_path, api_token=TOKEN)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    queued = http.post("/repos/Tool-Repo/tasks/make", json={"inputs": {"count": 1}}, headers=headers)
    path = f"/runs/{queued.json()['run_id']}/output/stdout"
    write_output(app, queued.json()["run_id"], stdout=b"private")

    # Act
    missing = http.get(path)
    wrong = http.get(path, headers={"Authorization": "Bearer nope"})
    right = http.get(path, headers=headers)

    # Assert
    assert (missing.status_code, wrong.status_code, right.status_code) == (401, 401, 200)
    assert "private" not in missing.text + wrong.text


def test_output_that_doesnt_exist_maps_to_status_codes(tmp_path: Path) -> None:
    # Arrange
    http, _ = repo_client(tmp_path)
    waiting = http.post("/repos/Tool-Repo/tasks/make", json={"inputs": {"count": 1}}).json()["run_id"]
    other = http.post("/runs", json={"task": "greet"}).json()["run_id"]

    # Act
    responses = [
        http.get(f"/runs/{path}")
        for path in ("nope/output/stdout", f"{waiting}/output/stdout", f"{other}/output/stdout")
    ]
    unknown_stream = http.get(f"/runs/{waiting}/output/events")

    # Assert
    assert [(r.status_code, r.json()["error"]) for r in responses] == [
        (404, "RunNotFoundError"),
        (404, "OutputNotFoundError"),
        (404, "OutputNotFoundError"),
    ]
    assert unknown_stream.status_code == 422


def test_health_counts_the_workers_without_naming_them(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path, api_token=TOKEN)

    # Act
    none = http.get("/health")
    with running_worker(app, "secret-host-1"):
        one = http.get("/health")

    # Assert
    assert (none.json()["workers"], one.json()["workers"]) == (0, 1)
    assert "secret-host" not in one.text


@pytest.mark.parametrize("path", ["/runs/{run_id}", "/runs?status=failed", "/runs"])
def test_dead_run_reads_as_abandoned(tmp_path: Path, path: str) -> None:
    # Arrange
    http, app = client(tmp_path)
    run_id = dead_run(app, app.queue.submit("greet", ctx=LogContext.start()))

    # Act
    body = http.get(path.format(run_id=run_id)).json()

    # Assert
    run = body[0] if isinstance(body, list) else body
    assert (run["run_id"], run["status"], run["error_code"]) == (run_id, "failed", "abandoned")


def test_queue_leaves_out_a_dead_run(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    dead_run(app, app.queue.submit("greet", ctx=LogContext.start()))

    # Act / Assert
    assert http.get("/runs/queue").json() == []
