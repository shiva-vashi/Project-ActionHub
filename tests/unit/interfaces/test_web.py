"""Tests for the web UI with FastAPI's TestClient."""

import html
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from helpers.app import dead_run, make_app, running_worker, write_output
from helpers.engine import build_registry
from helpers.repos import (
    inputs_manifest,
    manifest,
    onboard_inputs_repo,
    onboard_tool_repo,
    repo_entry,
    write_contract_dir,
    write_repo,
    write_tool_repo,
)
from project_action_hub import tasks
from project_action_hub.core.exceptions import ConfigError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import RunRecord, RunStatus, TaskRegistry
from project_action_hub.interfaces import web
from project_action_hub.interfaces.web.repo_routes import OTHER, by_category
from project_action_hub.interfaces.web.run_info import run_title
from project_action_hub.interfaces.web.run_routes import RECENT
from project_action_hub.tasks.app import internals

SAME_SITE = {"Origin": "http://testserver"}


def client(tmp_path: Path) -> tuple[TestClient, tasks.App]:
    app = make_app(tmp_path)
    return TestClient(web.create_app(app), follow_redirects=False), app


def repo_client(tmp_path: Path) -> tuple[TestClient, tasks.App]:
    """A client whose app has the tool repository onboarded."""
    onboard_tool_repo(tmp_path)
    return client(tmp_path)


def test_runs_page_shows_the_queue_and_the_form(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    run = app.queue.submit("greet", ctx=LogContext.start())

    # Act
    response = http.get("/runs")

    # Assert
    assert response.status_code == 200
    assert run.run_id in response.text
    assert '<option value="greet">' in response.text


def test_submit_form_queues_and_redirects_to_the_run(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)

    # Act
    response = http.post(
        "/runs",
        data={"task": "greet", "params": '{"name": "Ada"}', "priority": "5", "dry_run": "true"},
        headers=SAME_SITE,
    )

    # Assert
    assert response.status_code == 303
    run_id = response.headers["location"].rsplit("/", 1)[1]
    record = app.queue.get(run_id)
    assert (record.priority, record.dry_run, record.source, record.params) == (5, True, "web", {"name": "Ada"})


def test_submit_form_invalid_scope_name_is_bad_input(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path, registry=build_registry())
    http = TestClient(web.create_app(app))

    # Act
    response = http.post("/runs", data={"task": "per-scope", "scope": "Bad Scope"}, headers=SAME_SITE)

    # Assert
    assert response.status_code == 422
    assert "Scope &#39;Bad Scope&#39; isn&#39;t a valid name" in response.text
    assert app.queue.queued() == []


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"task": "greet", "params": "{bad"}, "Inputs aren&#39;t JSON"),
        ({"task": "greet", "params": "[1]"}, "must be a JSON object"),
        ({"task": "greet", "priority": "high"}, "isn&#39;t a whole number"),
        ({"task": "greet", "params": '{"x": 1}'}, "Invalid inputs for greet"),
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
    response = client(tmp_path)[0].post("/runs", data={"task": "greet"}, headers=headers)

    # Assert
    assert response.status_code == 403


def test_run_page_cancel_and_priority(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    done = app.queue.submit("greet", ctx=LogContext.start())
    tasks.run_here(app, done.run_id)
    waiting = app.queue.submit("greet", ctx=LogContext.start())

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
    assert "&#34;greeting&#34;: &#34;hello world&#34;" in page.text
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


# Repositories


def test_home_shows_a_card_per_repository_with_its_badges(tmp_path: Path) -> None:
    # Arrange
    good = write_tool_repo(tmp_path / "repos" / "Tool-Repo")
    broken = write_repo(tmp_path / "broken", "not json")
    write_contract_dir(tmp_path / "contract", [repo_entry(good, "Tool-Repo"), repo_entry(broken, "Broken")])
    http, _ = client(tmp_path)

    # Act
    response = http.get("/")

    # Assert
    assert response.status_code == 200
    text = response.text
    assert '<a href="/repos/Tool-Repo">Tool-Repo</a>' in text
    assert "A tool for tests." in text
    assert '<span class="badge ok">Usable</span>' in text
    assert '<span class="badge">2 tasks</span>' in text
    assert '<span class="badge bad">Unusable</span>' in text
    assert '<span class="badge bad">1 problem</span>' in text
    assert "can&#39;t be read" in text
    assert '<span class="dot bad" aria-hidden="true"></span>Broken' in text


def test_home_with_no_repositories_says_so(tmp_path: Path) -> None:
    # Arrange
    write_contract_dir(tmp_path / "contract")

    # Act
    response = client(tmp_path)[0].get("/")

    # Assert
    assert response.status_code == 200
    assert "No repositories are onboarded yet" in response.text


def test_catalog_that_cant_load_fails_home_but_not_other_pages(tmp_path: Path) -> None:
    # Arrange: no contract folder
    http, _ = client(tmp_path)

    # Act
    home = http.get("/")
    runs = http.get("/runs")

    # Assert
    assert home.status_code == 503
    assert "contract validator" in home.text
    assert runs.status_code == 200
    assert "The repositories can't be read" in runs.text


def test_reload_reads_the_catalog_again(tmp_path: Path) -> None:
    # Arrange
    http, _ = repo_client(tmp_path)
    http.get("/")
    changed = manifest("Tool-Repo")
    changed["app"]["description"] = "Changed on disk."
    write_repo(tmp_path / "repos" / "Tool-Repo", changed)

    # Act
    refused = http.post("/repos/reload")
    before = http.get("/").text
    reloaded = http.post("/repos/reload", headers=SAME_SITE)
    after = http.get("/").text

    # Assert
    assert refused.status_code == 403
    assert "Changed on disk." not in before
    assert (reloaded.status_code, reloaded.headers["location"]) == (303, "/")
    assert "Changed on disk." in after


def test_repo_page_groups_tasks_by_category(tmp_path: Path) -> None:
    # Arrange
    root = write_repo(tmp_path / "video", manifest())
    write_contract_dir(tmp_path / "contract", [repo_entry(root)])

    # Act
    text = client(tmp_path)[0].get("/repos/Video-Maker").text

    # Assert
    assert text.index("<h2>publishing</h2>") < text.index(f"<h2>{OTHER}</h2>")
    assert '<a href="/repos/Video-Maker/tasks/create-playlist">create-playlist</a>' in text
    assert "2 inputs, 1 required" in text
    assert '<span class="badge warn">exclusive</span>' in text
    assert '<span class="badge">prints only</span>' in text


def test_repo_page_of_unusable_repository_lists_its_problems(tmp_path: Path) -> None:
    # Arrange
    broken = write_repo(tmp_path / "broken", "not json")
    write_contract_dir(tmp_path / "contract", [repo_entry(broken, "Broken")])

    # Act
    response = client(tmp_path)[0].get("/repos/Broken")

    # Assert
    assert response.status_code == 200
    assert "can't be used" in response.text
    assert "0 tasks" in response.text


def test_by_category_sorts_categories_and_puts_other_last(tmp_path: Path) -> None:
    # Arrange
    root = write_repo(tmp_path / "video", manifest())
    write_contract_dir(tmp_path / "contract", [repo_entry(root)])
    repo = make_app(tmp_path).repos.get("Video-Maker")

    # Act
    groups = by_category(repo.tasks)

    # Assert
    assert [(name, [t.name for t in group]) for name, group in groups] == [
        ("publishing", ["create-playlist"]),
        (OTHER, ["status"]),
    ]


@pytest.mark.parametrize("path", ["/repos/Nope", "/repos/Tool-Repo/tasks/nope", "/runs/run-nope/progress"])
def test_unknown_repository_task_or_run_is_not_found(tmp_path: Path, path: str) -> None:
    # Act
    response = repo_client(tmp_path)[0].get(path)

    # Assert
    assert response.status_code == 404


@pytest.mark.parametrize("name", ["Tool Repo #1?", "50% off", "a\\b", "x&y=z"])
def test_links_to_a_repository_with_url_characters_in_its_name_work(tmp_path: Path, name: str) -> None:
    # Arrange
    root = write_tool_repo(tmp_path / "repos" / "tool", name)
    write_contract_dir(tmp_path / "contract", [repo_entry(root, name)])
    http, _ = client(tmp_path)
    home = http.get("/").text
    repo_link = re.search(r'<h2><a href="([^"]+)">', home)
    assert repo_link is not None

    # Act
    repo_page = http.get(html.unescape(repo_link.group(1)))
    task_link = re.search(r'<h3><a href="([^"]+/tasks/make)">', repo_page.text)
    assert task_link is not None
    task_page = http.get(html.unescape(task_link.group(1)))

    # Assert
    assert (repo_page.status_code, task_page.status_code) == (200, 200)
    assert html.escape(name) in task_page.text


# Task forms


def test_task_page_shows_a_field_per_input_and_a_dry_run_box(tmp_path: Path) -> None:
    # Act
    text = repo_client(tmp_path)[0].get("/repos/Tool-Repo/tasks/make").text

    # Assert
    assert '<form class="panel" method="post" action="/repos/Tool-Repo/tasks/make">' in text
    assert 'name="input.count" type="number" step="1"' in text
    assert 'min="0"' in text
    assert 'name="input.sleep" type="number" step="any"' in text
    assert 'name="input.bad_events" type="checkbox" value="true"' in text
    assert '<span class="required" title="required">*</span>' in text
    assert 'name="dry_run" value="true"' in text


def test_task_page_without_inputs_or_dry_run_says_so(tmp_path: Path) -> None:
    # Act
    text = repo_client(tmp_path)[0].get("/repos/Tool-Repo/tasks/hello").text

    # Assert
    assert "This task takes no inputs." in text
    assert 'name="dry_run"' not in text


def test_task_page_shows_rules_as_notes(tmp_path: Path) -> None:
    # Arrange
    root = write_repo(tmp_path / "video", manifest())
    write_contract_dir(tmp_path / "contract", [repo_entry(root)])

    # Act
    text = client(tmp_path)[0].get("/repos/Video-Maker/tasks/create-playlist").text

    # Assert
    assert "<li>tone needs name</li>" in text


def test_task_form_queues_a_run_and_redirects_to_it(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)

    # Act
    response = http.post(
        "/repos/Tool-Repo/tasks/make",
        data={"input.count": "2", "input.sleep": "", "input.bad_events": "true", "dry_run": "true"},
        headers=SAME_SITE,
    )

    # Assert
    assert response.status_code == 303
    record = app.queue.get(response.headers["location"].rsplit("/", 1)[1])
    assert record.params == {"repo": "Tool-Repo", "task": "make", "inputs": {"count": 2, "bad_events": True}}
    assert (record.dry_run, record.source) == (True, "web")


@pytest.mark.parametrize(
    ("task", "data", "message"),
    [
        pytest.param("make", {"input.count": "x"}, "count: &#39;x&#39; isn&#39;t a whole number", id="unreadable"),
        pytest.param("make", {"input.count": "-1"}, "-1 is less than the minimum of 0", id="out-of-range"),
        pytest.param("make", {}, "&#39;count&#39; is a required property", id="missing"),
        pytest.param(
            "make", {"input.count": "1", "priority": "1.5"}, "&#39;1.5&#39; isn&#39;t a whole number", id="priority"
        ),
        pytest.param("make", {"input.count": "1", "priority": "9" * 20}, "is too large", id="huge-priority"),
        pytest.param("hello", {"dry_run": "true"}, "hello has no dry run", id="no-dry-run"),
    ],
)
def test_task_form_bad_request_shows_the_form_again_with_the_error(
    tmp_path: Path, task: str, data: dict[str, str], message: str
) -> None:
    # Arrange
    http, app = repo_client(tmp_path)

    # Act
    response = http.post(f"/repos/Tool-Repo/tasks/{task}", data=data, headers=SAME_SITE)

    # Assert
    assert response.status_code == 422
    assert '<p class="error" role="alert">' in response.text
    assert message in response.text
    assert app.queue.queued() == []


def test_task_form_bad_request_keeps_what_was_entered(tmp_path: Path) -> None:
    # Act
    response = repo_client(tmp_path)[0].post(
        "/repos/Tool-Repo/tasks/make",
        data={"input.count": "x", "input.bad_events": "true", "dry_run": "true", "priority": "7"},
        headers=SAME_SITE,
    )

    # Assert
    assert 'name="input.count" type="number" step="1" value="x"' in response.text
    assert 'name="input.bad_events" type="checkbox" value="true" checked' in response.text
    assert 'name="dry_run" value="true" checked' in response.text
    assert 'name="priority" type="number" step="1" value="7"' in response.text


def test_task_form_from_another_site_is_refused(tmp_path: Path) -> None:
    # Act
    response = repo_client(tmp_path)[0].post("/repos/Tool-Repo/tasks/make", data={"input.count": "1"})

    # Assert
    assert response.status_code == 403


# Run progress


def test_queued_repo_run_page_waits_and_polls(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=LogContext.start())

    # Act
    text = http.get(f"/runs/{run.run_id}").text

    # Assert
    assert "<h1>Tool-Repo · make" in text
    assert '<a href="/repos/Tool-Repo/tasks/make">make</a>' in text
    assert f'data-progress-url="/runs/{run.run_id}/progress"' in text
    assert 'data-status="queued" data-finished="false"' in text
    assert "Waiting for a worker to start it." in text
    assert '<noscript><meta http-equiv="refresh" content="5"></noscript>' in text


def test_finished_repo_run_page_shows_its_progress(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 2}, ctx=LogContext.start())
    tasks.run_here(app, run.run_id)

    # Act
    page = http.get(f"/runs/{run.run_id}").text
    panel = http.get(f"/runs/{run.run_id}/progress")

    # Assert
    assert "2/2 done · attempt 1" in page
    assert 'aria-valuenow="2"' in page
    assert "outcome succeeded, exit 0" in page
    assert "Item 1" in page
    assert "INFO dry_run=False" in page
    assert "noscript" not in page
    assert panel.status_code == 200
    assert 'data-status="succeeded" data-finished="true"' in panel.text
    assert "<html" not in panel.text


def test_repo_run_that_never_started_its_command_says_so(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=LogContext.start())
    app.queue.cancel(run.run_id, ctx=LogContext.start())

    # Act
    text = http.get(f"/runs/{run.run_id}/progress").text

    # Assert
    assert "The run ended before its command started." in text


def test_runs_list_names_the_repository_task(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    repo_run = tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=LogContext.start(), dry_run=True)
    other = app.queue.submit("greet", ctx=LogContext.start())

    # Act
    text = http.get("/runs").text

    # Assert
    assert 'Tool-Repo · make <span class="badge">dry run</span>' in text
    assert (run_title(repo_run), run_title(other)) == ("Tool-Repo · make", "greet")


@pytest.mark.parametrize(
    ("path", "kind"),
    [("/static/app.css", "text/css")]
    + [(f"/static/{name}.js", "javascript") for name in ("theme", "reload", "schedule_form", "run_page")],
)
def test_static_files_are_served(tmp_path: Path, path: str, kind: str) -> None:
    # Act
    response = client(tmp_path)[0].get(path)

    # Assert
    assert response.status_code == 200
    assert kind in response.headers["content-type"]


# A repository run's output


def repo_run(app: tasks.App) -> str:
    return tasks.queue_repo_task(app, "Tool-Repo", "make", {"count": 1}, ctx=LogContext.start()).run_id


def streams(page: str) -> dict[str, str]:
    """The page's output boxes: stream name → the box's HTML."""
    found = re.findall(r'<details class="stream" data-keep="(\w+)" open>(.*?)</details>', page, re.DOTALL)
    return dict(found)


def test_run_page_shows_each_streams_tail_size_and_link(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = repo_run(app)
    write_output(app, run_id, stdout=b"".join(b"line %d\n" % n for n in range(300)), stderr=b"")

    # Act
    page = streams(http.get(f"/runs/{run_id}").text)
    panel = streams(http.get(f"/runs/{run_id}/progress").text)

    # Assert
    assert page == panel
    assert list(page) == ["stdout", "stderr"]
    assert "2.6 kB" in page["stdout"]
    assert "The last 200 lines." in page["stdout"]
    assert f'<a href="/runs/{run_id}/output/stdout">' in page["stdout"]
    assert ">\nline 100\n" in page["stdout"]
    assert "line 299</pre>" in page["stdout"]
    assert "empty" in page["stderr"]
    assert "<a " not in page["stderr"]
    assert " hidden>" in page["stderr"]


def test_run_page_escapes_the_output(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = repo_run(app)
    write_output(app, run_id, stdout=b"</pre><script>alert(1)</script>", stderr=b"<img src=x onerror=alert(1)>")

    # Act
    pages = [http.get(f"/runs/{run_id}{path}").text for path in ("", "/progress")]

    # Assert
    for page in pages:
        assert "&lt;/pre&gt;&lt;script&gt;alert(1)&lt;/script&gt;</pre>" in page
        assert "<script>alert" not in page
        assert "<img" not in page


def test_run_page_without_output_files_says_why(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = repo_run(app)

    # Act
    waiting = streams(http.get(f"/runs/{run_id}").text)
    app.queue.cancel(run_id, ctx=LogContext.start())
    ended = streams(http.get(f"/runs/{run_id}").text)

    # Assert
    assert "not started" in waiting["stdout"]
    assert "not available" in ended["stderr"]
    assert "The command never started, or its output was deleted." in ended["stderr"]
    assert "<a " not in ended["stderr"]


def test_run_of_another_task_has_no_output_section(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    run = app.queue.submit("greet", ctx=LogContext.start())
    write_output(app, run.run_id, stdout=b"text")

    # Act
    page = http.get(f"/runs/{run.run_id}")
    file = http.get(f"/runs/{run.run_id}/output/stdout")

    # Assert
    assert 'id="output"' not in page.text
    assert file.status_code == 404


def test_output_file_is_plain_text_never_html(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = repo_run(app)
    text = "<html><script>alert(1)</script> é✓\r\n" * 5000
    write_output(app, run_id, stdout=text.encode())

    # Act
    response = http.get(f"/runs/{run_id}/output/stdout")

    # Assert
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.text == text


@pytest.mark.parametrize(
    ("path", "status"),
    [
        pytest.param("run-nope/output/stdout", 404, id="unknown-run"),
        pytest.param("{run}/output/stderr", 404, id="no-file"),
        pytest.param("{run}/output/events.jsonl", 422, id="unknown-stream"),
        pytest.param("{run}/output/..%2F..%2Fsecret.txt", 404, id="path-in-the-stream"),
        pytest.param("..%2F{run}/output/stdout", 404, id="path-in-the-run"),
        pytest.param("..%5C{run}/output/stdout", 404, id="windows-path-in-the-run"),
    ],
)
def test_output_file_only_answers_for_stored_runs_and_fixed_names(tmp_path: Path, path: str, status: int) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = repo_run(app)
    folder = write_output(app, run_id, stdout=b"text")
    (folder / "events.jsonl").write_text("{}", encoding="utf-8")
    (folder.parent / "secret.txt").write_text("secret", encoding="utf-8")

    # Act
    response = http.get(f"/runs/{path.format(run=run_id)}")

    # Assert
    assert response.status_code == status


# Whether a worker is running, and runs that died with theirs

NO_WORKER_NOTE = "queued runs don't start"


@pytest.mark.parametrize("path", ["/", "/runs", "/repos/Tool-Repo", "/repos/Tool-Repo/tasks/make", "/repos/none"])
def test_sidebar_of_every_page_says_whether_a_worker_is_running(tmp_path: Path, path: str) -> None:
    # Arrange
    http, app = repo_client(tmp_path)

    # Act
    without = http.get(path).text
    with running_worker(app):
        with_one = http.get(path).text
        with running_worker(app, "w-2"):
            with_two = http.get(path).text

    # Assert
    assert "No worker running" in without
    assert "1 worker running" in with_one
    assert "2 workers running" in with_two


def test_runs_page_without_a_worker_says_how_to_start_one(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)

    # Act
    without = http.get("/runs").text
    with running_worker(app):
        with_one = http.get("/runs").text

    # Assert
    assert NO_WORKER_NOTE in without
    assert f"<code>{tasks.worker_command(app)}</code>" in html.unescape(without)
    assert NO_WORKER_NOTE not in with_one


@pytest.mark.parametrize("repo_task", [True, False])
def test_queued_run_page_without_a_worker_says_so_once(tmp_path: Path, repo_task: bool) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = repo_run(app) if repo_task else app.queue.submit("greet", ctx=LogContext.start()).run_id

    # Act
    without = http.get(f"/runs/{run_id}").text
    with running_worker(app):
        with_one = http.get(f"/runs/{run_id}").text
    app.queue.cancel(run_id, ctx=LogContext.start())
    finished = http.get(f"/runs/{run_id}").text

    # Assert
    assert [text.count(NO_WORKER_NOTE) for text in (without, with_one, finished)] == [1, 0, 0]


def test_progress_polling_updates_the_note_and_the_sidebar_line(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    url = f"/runs/{repo_run(app)}/progress"

    # Act
    without = http.get(url).text
    with running_worker(app):
        with_one = http.get(url).text

    # Assert: the sidebar's line carries the data-part the page's script replaces it by
    assert NO_WORKER_NOTE in without
    assert NO_WORKER_NOTE not in with_one
    assert 'data-part="worker"' in with_one
    assert "1 worker running" in with_one


def test_progress_polling_reaches_the_end_of_a_dead_run(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    run_id = repo_run(app)
    internals(app).engine.store.claim(run_id, worker_id="w-dead", host="h")
    internals(app).engine.store.set_pid(run_id, 4242)
    internals(app).engine.store.step_started(run_id, 1, "run")

    # Act: the worker is alive, then gone
    with running_worker(app, "w-dead"):
        alive = http.get(f"/runs/{run_id}/progress").text
    dead = http.get(f"/runs/{run_id}/progress").text
    page = http.get(f"/runs/{run_id}").text

    # Assert
    assert 'data-status="running" data-finished="false"' in alive
    assert 'data-status="failed" data-finished="true"' in dead
    assert "[abandoned]" in page
    assert "not finished" in page  # the step it was in


def test_runs_page_lists_a_dead_run_as_failed(tmp_path: Path) -> None:
    # Arrange
    http, app = client(tmp_path)
    run_id = dead_run(app, app.queue.submit("greet", ctx=LogContext.start()))

    # Act
    text = http.get("/runs").text

    # Assert
    assert text.index("<h2>Recent</h2>") < text.index(run_id)
    assert "[abandoned]" in text


# Run again


class PostedForm(HTMLParser):
    """The fields of a page's POST form for a task, as a browser would send them."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.data: dict[str, str] = {}
        self._inside = False
        self._select = self._textarea = ""
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._inside = "/tasks/" in values.get("action", "")
        if not self._inside:
            return
        if tag == "input" and (values.get("type") != "checkbox" or "checked" in values):
            self.data[values["name"]] = values["value"]
        elif tag == "textarea":
            self._textarea = values["name"]
            self.data[self._textarea] = ""
        elif tag == "select":
            self._select = values["name"]
        elif tag == "option" and (self._select not in self.data or "selected" in values):
            self.data[self._select] = values["value"]

    def handle_data(self, data: str) -> None:
        if self._textarea:
            self.data[self._textarea] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea":
            self._textarea = ""
        elif tag == "form":
            self._inside = False


EVERY = "/repos/Inputs-Repo/tasks/every"


def inputs_client(tmp_path: Path) -> tuple[TestClient, tasks.App]:
    """A client whose app has the repository that takes every type of input onboarded."""
    onboard_inputs_repo(tmp_path)
    return client(tmp_path)


def queue_every(app: tasks.App, inputs: dict[str, Any], *, dry_run: bool = False) -> RunRecord:
    return tasks.queue_repo_task(app, "Inputs-Repo", "every", inputs, ctx=LogContext.start(), dry_run=dry_run)


def make_run(app: tasks.App, task: str = "make") -> RunRecord:
    inputs = {"count": 1} if task == "make" else {}
    return tasks.queue_repo_task(app, "Tool-Repo", task, inputs, ctx=LogContext.start())


@pytest.mark.parametrize(
    "inputs",
    [
        pytest.param({}, id="nothing-optional"),
        pytest.param({"name": 'a "b" <c> & é'}, id="text"),
        pytest.param({"count": -2}, id="integer"),
        pytest.param({"count": 0}, id="zero"),
        pytest.param({"ratio": 0.1}, id="number"),
        pytest.param({"ratio": 1e-07}, id="small-number"),
        pytest.param({"tone": "bright"}, id="text-enum"),
        pytest.param({"scale": 1.0}, id="number-enum-written-as-a-whole-number"),
        pytest.param({"scale": 2.5}, id="number-enum"),
        pytest.param({"overwrite": True}, id="ticked-box"),
        pytest.param({"upload": False}, id="false-when-the-default-is-true"),
        pytest.param({"upload": True}, id="true-when-the-default-is-true"),
        pytest.param({"tags": ["x y", "<z>", "&amp;"]}, id="text-array"),
        pytest.param({"sizes": [3, 0, -1]}, id="integer-array"),
        pytest.param({"priority": "high", "dry_run": True}, id="named-like-run-options"),
    ],
)
@pytest.mark.parametrize("dry_run", [False, True])
def test_run_again_form_submitted_unchanged_queues_the_same_run(
    tmp_path: Path, inputs: dict[str, Any], dry_run: bool
) -> None:
    # Arrange
    http, app = inputs_client(tmp_path)
    first = queue_every(app, {"name": "n", **inputs}, dry_run=dry_run)

    # Act
    page = http.get(f"{EVERY}?from={first.run_id}").text
    response = http.post(EVERY, data=PostedForm(page).data, headers=SAME_SITE)

    # Assert
    assert response.status_code == 303
    again = app.queue.get(response.headers["location"].rsplit("/", 1)[1])
    assert again.run_id != first.run_id
    assert (again.params, again.dry_run, again.priority) == (first.params, dry_run, 0)
    assert "left out" not in page


def test_run_again_link_carries_only_the_run_id_and_queues_nothing(tmp_path: Path) -> None:
    # Arrange
    http, app = inputs_client(tmp_path)
    run = queue_every(app, {"name": "secret text"})

    # Act
    link = re.search(r'<a class="button" href="([^"]+)">Run again</a>', http.get(f"/runs/{run.run_id}").text)
    assert link is not None
    page = http.get(link.group(1))

    # Assert
    assert link.group(1) == f"{EVERY}?from={run.run_id}"
    assert 'value="secret text"' in page.text
    assert f'Filled in from <a href="/runs/{run.run_id}">' in page.text
    assert [r.run_id for r in app.queue.queued()] == [run.run_id]


@pytest.mark.parametrize("source", ["unknown", "other-task", "other-repo", "not-a-repo-task"])
def test_run_again_from_a_run_of_something_else_shows_the_empty_form(tmp_path: Path, source: str) -> None:
    # Arrange: two repositories with the same tasks
    entries = [repo_entry(write_tool_repo(tmp_path / name, name), name) for name in ("Tool-Repo", "Other-Repo")]
    write_contract_dir(tmp_path / "contract", entries)
    http, app = client(tmp_path)
    ctx = LogContext.start()
    if source == "unknown":
        run_id = "run-<b>nope"
    elif source == "other-task":
        run_id = make_run(app, "hello").run_id
    elif source == "other-repo":
        run_id = tasks.queue_repo_task(app, "Other-Repo", "make", {"count": 7}, ctx=ctx, dry_run=True).run_id
    else:
        run_id = app.queue.submit("greet", ctx=ctx).run_id

    # Act
    response = http.get("/repos/Tool-Repo/tasks/make", params={"from": run_id})

    # Assert
    assert response.status_code == 200
    assert "isn&#39;t a run of Tool-Repo make, so the form is empty." in response.text
    assert "Filled in from" not in response.text
    assert set(PostedForm(response.text).data.values()) == {""}
    assert "<b>nope" not in response.text


def test_run_again_names_what_the_changed_task_cant_take(tmp_path: Path) -> None:
    # Arrange: after the run, one input goes, one enum loses the value used, and the dry run goes
    root = onboard_inputs_repo(tmp_path)
    http, app = client(tmp_path)
    run = queue_every(app, {"name": "n", "tone": "calm", "sizes": [1]}, dry_run=True)
    document = inputs_manifest()
    task = document["tasks"][0]
    del task["inputs"]["properties"]["sizes"]
    task["inputs"]["properties"]["tone"]["enum"] = ["bright"]
    task["supports_dry_run"] = False
    write_repo(root, document)
    http.post("/repos/reload", headers=SAME_SITE)

    # Act
    text = http.get(f"{EVERY}?from={run.run_id}").text

    # Assert
    assert "<li>sizes is no longer an input of this task, so it was left out.</li>" in text
    assert "<li>tone can&#39;t be entered here as that run had it, so it was left out.</li>" in text
    assert "this would be a real run" in text
    data = PostedForm(text).data
    assert (data["input.name"], data["input.tone"]) == ("n", "")
    assert "dry_run" not in data


@pytest.mark.parametrize("gone", ["repo", "task", "catalog"])
def test_run_page_of_a_task_that_is_gone_has_no_run_again_link(tmp_path: Path, gone: str) -> None:
    # Arrange
    root = onboard_inputs_repo(tmp_path)
    run = queue_every(client(tmp_path)[1], {"name": "n"})
    if gone == "repo":
        write_contract_dir(tmp_path / "contract")
    elif gone == "task":
        document = inputs_manifest()
        document["tasks"][0]["name"] = "renamed"
        write_repo(root, document)
    else:
        (tmp_path / "contract" / "repos.json").write_text("not json", encoding="utf-8")

    # Act
    response = client(tmp_path)[0].get(f"/runs/{run.run_id}")

    # Assert
    assert response.status_code == 200
    assert "Inputs-Repo · every" in response.text
    assert "Run again" not in response.text


def test_task_form_priority_is_the_runs_and_never_the_input_of_that_name(tmp_path: Path) -> None:
    # Arrange
    http, app = inputs_client(tmp_path)

    # Act
    response = http.post(
        EVERY,
        data={"input.name": "n", "input.priority": "high", "input.dry_run": "true", "priority": "6"},
        headers=SAME_SITE,
    )

    # Assert
    run = app.queue.get(response.headers["location"].rsplit("/", 1)[1])
    assert (run.priority, run.dry_run) == (6, False)
    assert run.params["inputs"] == {"name": "n", "priority": "high", "dry_run": True}


# Last runs


def last_runs(page: str) -> list[str]:
    """Each card's last-run line, as text."""
    lines = re.findall(r'<p class="last-run muted">(.*?)</p>', page, re.DOTALL)
    return [" ".join(re.sub(r"<[^>]+>", " ", line).split()) for line in lines]


def test_repo_page_shows_each_tasks_last_run_queued_ones_included(tmp_path: Path) -> None:
    # Arrange: the older run finished, the newer one never started
    http, app = repo_client(tmp_path)
    app.queue.cancel(make_run(app).run_id, ctx=LogContext.start())
    newest = make_run(app)

    # Act
    text = http.get("/repos/Tool-Repo").text

    # Assert
    when = newest.created_at[:16].replace("T", " ")
    assert last_runs(text) == [f"Last run: queued {when} UTC", "No recent runs"]
    assert f'<a href="/runs/{newest.run_id}"><span class="status queued">' in text


def test_home_shows_each_repositorys_last_run(tmp_path: Path) -> None:
    # Arrange
    entries = [repo_entry(write_tool_repo(tmp_path / name, name), name) for name in ("Tool-Repo", "Other-Repo")]
    write_contract_dir(tmp_path / "contract", entries)
    http, app = client(tmp_path)
    make_run(app)
    newest = make_run(app, "hello")
    tasks.run_here(app, newest.run_id)

    # Act
    text = http.get("/").text

    # Assert
    first, second = last_runs(text)
    assert first.startswith("Last run: succeeded ")
    assert second == "No recent runs"
    assert f'<a href="/runs/{newest.run_id}">' in text


@pytest.mark.parametrize("path", ["/", "/repos/Tool-Repo", "/repos/Tool-Repo/tasks/make"])
def test_last_run_that_died_shows_as_failed(tmp_path: Path, path: str) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    dead_run(app, make_run(app))

    # Act
    text = http.get(path).text

    # Assert
    assert '<span class="status failed">failed</span>' in text


def test_task_page_lists_its_latest_runs_newest_first(tmp_path: Path) -> None:
    # Arrange
    http, app = repo_client(tmp_path)
    runs = [make_run(app).run_id for _ in range(6)]
    make_run(app, "hello")

    # Act
    text = http.get("/repos/Tool-Repo/tasks/make").text

    # Assert
    listed = re.findall(r'<li>\s*<a href="/runs/([^"]+)">', text)
    assert listed == runs[:0:-1]


# Filtering the Runs page


def shown_runs(page: str) -> tuple[list[str], set[str]]:
    """The page's table headings and the IDs of the runs in the tables."""
    headings = re.findall(r"<h2>(Running|Queued|Recent)</h2>", page)
    return headings, set(re.findall(r'<td><a href="/runs/([^"]+)">', page))


def test_runs_page_filters_by_repository_and_status(tmp_path: Path) -> None:
    # Arrange
    entries = [repo_entry(write_tool_repo(tmp_path / name, name), name) for name in ("Tool-Repo", "Other-Repo")]
    write_contract_dir(tmp_path / "contract", entries)
    http, app = client(tmp_path)

    def run(repo: str, status: RunStatus) -> str:
        run_id = tasks.queue_repo_task(app, repo, "hello", ctx=LogContext.start()).run_id
        if status is not RunStatus.QUEUED:
            internals(app).engine.store.claim(run_id, worker_id="w-live", host="h")
        if status not in (RunStatus.QUEUED, RunStatus.RUNNING):
            internals(app).engine.store.finish(run_id, status)
        return run_id

    ours = {status: run("Tool-Repo", status) for status in RunStatus}
    theirs = {status: run("Other-Repo", status) for status in RunStatus}
    greet = app.queue.submit("greet", ctx=LogContext.start()).run_id

    # Act
    with running_worker(app):
        pages = {
            query: shown_runs(http.get(f"/runs{query}").text)
            for query in (
                "?repo=&status=",
                "?repo=Tool-Repo",
                "?status=queued",
                "?status=failed",
                "?repo=Tool-Repo&status=running",
                "?repo=Tool-Repo&status=cancelled",
                "?repo=Gone",
            )
        }

    # Assert
    every = ["Running", "Queued", "Recent"]
    assert pages == {
        "?repo=&status=": (every, {*ours.values(), *theirs.values(), greet}),
        "?repo=Tool-Repo": (every, set(ours.values())),
        "?status=queued": (["Queued"], {ours[RunStatus.QUEUED], theirs[RunStatus.QUEUED], greet}),
        "?status=failed": (["Recent"], {ours[RunStatus.FAILED], theirs[RunStatus.FAILED]}),
        "?repo=Tool-Repo&status=running": (["Running"], {ours[RunStatus.RUNNING]}),
        "?repo=Tool-Repo&status=cancelled": (["Recent"], {ours[RunStatus.CANCELLED]}),
        "?repo=Gone": (every, set()),
    }


def test_runs_page_filter_stays_chosen_and_survives_the_refresh(tmp_path: Path) -> None:
    # Act
    text = repo_client(tmp_path)[0].get("/runs", params={"repo": "<Gone>", "status": "failed"}).text

    # Assert: a refresh without an address of its own loads this one again, query included
    assert '<noscript><meta http-equiv="refresh" content="10"></noscript>' in text
    assert 'data-reload-ms="10000"' in text
    assert '<option value="failed" selected>' in text
    assert '<option value="&lt;Gone&gt;" selected>&lt;Gone&gt; (not onboarded)</option>' in text
    assert '<a href="/runs">Show all</a>' in text


def test_runs_page_unknown_status_is_refused(tmp_path: Path) -> None:
    # Act
    response = client(tmp_path)[0].get("/runs?status=lost")

    # Assert
    assert response.status_code == 422
    assert "No run status &#39;lost&#39;" in response.text


def test_runs_page_without_a_task_to_queue_has_no_form(tmp_path: Path) -> None:
    # Arrange: as the app itself is, with only the internal repo-task
    registry = TaskRegistry()
    registry.add(tasks.REGISTRY.get(tasks.REPO_TASK))
    app = make_app(tmp_path, registry=registry)

    # Act
    text = TestClient(web.create_app(app)).get("/runs").text

    # Assert
    assert "Queue a run" not in text
    assert 'method="post"' not in text


def test_runs_page_lists_the_latest_finished_runs_behind_a_long_queue(tmp_path: Path) -> None:
    # Arrange: 26 finished runs, then more queued ones than the table holds
    http, app = client(tmp_path)
    finished = [app.queue.submit("greet", ctx=LogContext.start()).run_id for _ in range(RECENT + 1)]
    for run_id in finished:
        app.queue.cancel(run_id, ctx=LogContext.start())
    for _ in range(RECENT + 1):
        app.queue.submit("greet", ctx=LogContext.start())

    # Act
    recent = http.get("/runs").text.partition("<h2>Recent</h2>")[2]

    # Assert
    assert re.findall(r'<td><a href="/runs/([^"]+)">', recent) == finished[:0:-1]


@pytest.mark.parametrize(
    ("fields", "settings", "timeout", "retry"),
    [
        pytest.param(
            {},
            {},
            "no limit (ActionHub default)",
            "not run again automatically (the task doesn't say that's safe)",
            id="undeclared",
        ),
        pytest.param(
            {"timeout_seconds": 0, "retry": {"safe": True}},
            {"timeout_seconds": 60},
            "no limit (set by the task)",
            "run again automatically, up to 3 attempts in all",
            id="own-no-limit",
        ),
        pytest.param(
            {"timeout_seconds": 600, "retry": {"safe": True, "max_attempts": 2}},
            {"timeout_seconds": 60},
            "stopped after 600 s (set by the task)",
            "run again automatically, up to 2 attempts in all",
            id="own",
        ),
        pytest.param(
            {"retry": {"safe": True}},
            {"timeout_seconds": 60, "max_attempts": 1},
            "stopped after 60 s (ActionHub default)",
            "not run again automatically (ActionHub allows one attempt)",
            id="hub-limits",
        ),
    ],
)
def test_task_page_shows_the_timeout_and_the_retry_rule(
    tmp_path: Path, fields: dict[str, Any], settings: dict[str, Any], timeout: str, retry: str
) -> None:
    # Arrange
    onboard_tool_repo(tmp_path, **fields)
    http = TestClient(web.create_app(make_app(tmp_path, **settings)))

    # Act
    text = html.unescape(http.get("/repos/Tool-Repo/tasks/make").text)

    # Assert
    assert f"Timeout: {timeout}" in text
    assert f"After a timeout, failure or crash: {retry}" in text
