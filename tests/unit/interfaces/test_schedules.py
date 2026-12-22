"""Tests for the schedules in the web UI, the API and the console: the same schedules, by the same rules."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from helpers.app import clear_app_environment, make_app, make_config_dir, running_worker
from helpers.clock import FakeClock
from helpers.repos import onboard_inputs_repo, onboard_tool_repo, tool_manifest, write_repo
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import EXIT_FAILED, EXIT_OK, RunStatus
from project_action_hub.interfaces import api, console, web
from project_action_hub.tasks.app import internals
from project_action_hub.tasks.scheduling import build_schedule_queuer

CTX = LogContext.start("trk-schedules")
SAME_SITE = {"Origin": "http://testserver"}
START = datetime(2027, 1, 5, 5, 0, tzinfo=UTC)  # a Tuesday
DAILY = tasks.Timing(every="daily", at="06:00")
NEW = "/repos/Tool-Repo/tasks/make/schedule"


@pytest.fixture
def app(tmp_path: Path) -> tasks.App:
    onboard_tool_repo(tmp_path)
    return make_app(tmp_path, clock=FakeClock(START))


def pages(app: tasks.App) -> TestClient:
    return TestClient(web.create_app(app), follow_redirects=False)


def add(app: tasks.App, **options: Any) -> int:
    state = tasks.create_schedule(app, "Tool-Repo", "make", {"count": 1}, timing=DAILY, ctx=CTX, **options)
    return state.schedule.schedule_id


def queue_due(app: tasks.App, after: timedelta) -> None:
    """Move the clock on by `after`, and let a worker queue what's due then."""
    clock = internals(app).engine.clock
    assert isinstance(clock, FakeClock)
    clock.advance(after.total_seconds())
    build_schedule_queuer(app, CTX).queue_due()


# Web UI


def test_task_page_links_to_the_schedule_form(app: tasks.App) -> None:
    assert f'href="{NEW}">Schedule this task</a>' in pages(app).get("/repos/Tool-Repo/tasks/make").text


def test_new_form_creates_a_schedule_and_opens_it(app: tasks.App) -> None:
    # Arrange
    http = pages(app)
    form = {
        "every": "weekly",
        "at": "06:30",
        "minute": "0",
        "day": ["thu", "mon"],
        "input.count": "4",
        "dry_run": "true",
    }

    # Act
    shown = http.get(NEW)
    created = http.post(NEW, data=form, headers=SAME_SITE)

    # Assert
    assert 'name="input.count"' in shown.text
    assert re.findall(r'data-for="(.*?)"', shown.text) == ["hourly", "weekly", "daily weekly"]
    [state] = tasks.schedules(app)
    schedule = state.schedule
    assert (created.status_code, created.headers["location"]) == (303, f"/schedules/{schedule.schedule_id}")
    assert schedule.timing.describe() == "weekly on Mon, Thu at 06:30"
    assert (schedule.inputs, schedule.dry_run, schedule.enabled) == ({"count": 4}, True, True)
    assert app.queue.queued() == []


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"every": "daily", "at": "", "input.count": "1"}, "daily needs at"),
        ({"every": "weekly", "at": "06:00", "input.count": "1"}, "weekly needs days"),
        ({"every": "hourly", "minute": "x", "input.count": "1"}, "minute: "),
        ({"every": "", "at": "06:00", "input.count": "1"}, "every: "),
        ({"every": "daily", "at": "07:45", "input.count": "many"}, "count: &#39;many&#39; isn&#39;t a whole number"),
        ({"every": "daily", "at": "07:45"}, "&#39;count&#39; is a required property"),
    ],
)
def test_bad_form_shows_again_with_what_was_entered(app: tasks.App, form: dict[str, str], message: str) -> None:
    # Act
    response = pages(app).post(NEW, data=form, headers=SAME_SITE)

    # Assert
    assert response.status_code == 422
    assert message in response.text
    assert f'name="at" type="time" value="{form.get("at", "")}"' in response.text
    assert tasks.schedules(app) == []


def test_list_shows_next_run_last_run_and_result(app: tasks.App) -> None:
    # Arrange
    schedule_id = add(app)
    queue_due(app, timedelta(hours=1))
    [run] = app.queue.queued()
    internals(app).engine.store.claim(run.run_id, worker_id="w", host="h")
    internals(app).engine.store.finish(run.run_id, RunStatus.FAILED, exit_code=1)

    # Act
    text = pages(app).get("/schedules").text

    # Assert
    assert f'<a href="/schedules/{schedule_id}">Tool-Repo · make</a>' in text
    assert "daily at 06:00" in text
    assert "count=1" in text
    assert "Wed 2027-01-06 06:00" in text
    assert f'<a href="/runs/{run.run_id}"><span class="status failed">failed</span>' in text


def test_list_without_schedules_says_how_to_make_one(app: tasks.App) -> None:
    assert "No schedules yet" in pages(app).get("/schedules").text


def test_pages_say_when_no_worker_is_running(app: tasks.App) -> None:
    # Arrange
    http, note = pages(app), "</strong>, so schedules queue nothing."
    paths = ["/schedules", f"/schedules/{add(app)}", NEW]

    # Act
    without = [http.get(path).text for path in paths]
    with running_worker(app):
        with_one = [http.get(path).text for path in paths]

    # Assert
    assert all(note in text for text in without)
    assert not any(note in text for text in with_one)


def test_overdue_and_skipped_times_show(app: tasks.App) -> None:
    # Arrange: one run waits, so the next day's time is skipped
    http, schedule_id = pages(app), add(app)
    clock = internals(app).engine.clock
    assert isinstance(clock, FakeClock)
    clock.advance(3600)
    overdue = http.get("/schedules").text
    queue_due(app, timedelta(0))
    [run] = app.queue.queued()
    queue_due(app, timedelta(days=1))

    # Act
    skipped = [http.get(path).text for path in ("/schedules", f"/schedules/{schedule_id}")]

    # Assert
    assert 'Tue 2027-01-05 06:00 <span class="badge warn">due</span>' in overdue
    assert all(f"Skipped Wed 2027-01-06 06:00: its previous run, {run.run_id}, was still queued" in t for t in skipped)


def test_schedule_page_saves_the_form_unchanged_as_it_was(tmp_path: Path) -> None:
    # Arrange
    onboard_inputs_repo(tmp_path)
    app = make_app(tmp_path, clock=FakeClock(START))
    inputs = {"name": "a <b>", "count": 0, "tags": ["x", "y"], "upload": False}
    timing = tasks.Timing(every="weekly", days=("tue",), at="23:59")
    before = tasks.create_schedule(app, "Inputs-Repo", "every", inputs, timing=timing, ctx=CTX, dry_run=True).schedule
    path = f"/schedules/{before.schedule_id}"

    # Act
    text = pages(app).get(path).text
    form = {
        "every": "weekly",
        "day": ["tue"],
        "at": "23:59",
        "minute": "0",
        "dry_run": "true",
        "input.name": "a <b>",
        "input.count": "0",
        "input.tags": "x\r\ny",
        "input.upload": "false",
    }
    saved = pages(app).post(path, data=form, headers=SAME_SITE)

    # Assert
    for shown in ('value="weekly" selected', 'value="tue" checked', 'value="23:59"', "a &lt;b&gt;", ">x\ny</textarea>"):
        assert shown in text
    after = tasks.get_schedule(app, before.schedule_id).schedule
    assert saved.status_code == 303
    assert (after.timing, after.inputs, after.dry_run) == (timing, inputs, True)


def test_schedule_page_bad_edit_shows_the_error_and_changes_nothing(app: tasks.App) -> None:
    # Arrange
    schedule_id = add(app)

    # Act
    form = {"every": "daily", "at": "07:00", "input.count": "-1"}
    response = pages(app).post(f"/schedules/{schedule_id}", data=form, headers=SAME_SITE)

    # Assert
    assert response.status_code == 422
    assert "less than the minimum" in response.text
    assert 'name="at" type="time" value="07:00"' in response.text
    assert tasks.get_schedule(app, schedule_id).schedule.timing == DAILY


def test_schedule_page_pause_resume_and_delete(app: tasks.App) -> None:
    # Arrange
    http, path = pages(app), f"/schedules/{add(app)}"

    # Act
    paused = http.post(f"{path}/pause", headers=SAME_SITE), http.get(path).text
    resumed = http.post(f"{path}/resume", headers=SAME_SITE), http.get(path).text
    deleted = http.post(f"{path}/delete", headers=SAME_SITE)

    # Assert
    assert (paused[0].headers["location"], resumed[0].headers["location"]) == (path, path)
    assert '<span class="badge warn">paused</span>' in paused[1]
    assert '<span class="badge ok">on</span>' in resumed[1]
    assert deleted.headers["location"] == "/schedules"
    assert http.get(path).status_code == 404


@pytest.mark.parametrize("action", ["", "/pause", "/resume", "/delete"])
def test_changes_from_another_site_are_refused(app: tasks.App, action: str) -> None:
    # Arrange
    schedule_id = add(app)
    form = {"every": "daily", "at": "07:00", "input.count": "1"}
    evil = {"Origin": "https://evil.example"}

    # Act
    changed = pages(app).post(f"/schedules/{schedule_id}{action}", data=form, headers=evil)
    created = pages(app).post(NEW, data=form, headers=evil)

    # Assert
    assert (changed.status_code, created.status_code) == (403, 403)
    assert [(s.schedule.timing, s.schedule.enabled) for s in tasks.schedules(app)] == [(DAILY, True)]


def test_schedule_whose_task_is_gone_shows_the_problem_and_no_form(app: tasks.App, tmp_path: Path) -> None:
    # Arrange
    schedule_id = add(app)
    document = tool_manifest()
    document["tasks"][0]["name"] = "make-more"
    write_repo(tmp_path / "repos" / "Tool-Repo", document)
    app.repos.reload()

    # Act
    listed, page = pages(app).get("/schedules").text, pages(app).get(f"/schedules/{schedule_id}").text

    # Assert
    assert '<span class="badge bad">problem</span> Tool-Repo has no task &#39;make&#39;.' in listed
    assert "It queues nothing until this is fixed: Tool-Repo has no task" in page
    assert 'name="every"' not in page
    assert f'action="/schedules/{schedule_id}/pause"' in page


def test_run_page_links_back_to_its_schedule_while_that_exists(app: tasks.App) -> None:
    # Arrange
    schedule_id = add(app)
    queue_due(app, timedelta(hours=1))
    path = f"/runs/{app.queue.queued()[0].run_id}"

    # Act
    linked = pages(app).get(path).text
    tasks.delete_schedule(app, schedule_id, ctx=CTX)
    after_delete = pages(app).get(path).text

    # Assert
    link = f'<a href="/schedules/{schedule_id}">schedule:{schedule_id}</a>'
    assert link in linked
    assert link not in after_delete
    assert f"<td>schedule:{schedule_id}</td>" in after_delete


# API


def test_api_creates_reads_changes_and_deletes(app: tasks.App) -> None:
    # Arrange
    http = TestClient(api.create_app(app))
    body = {"repo": "Tool-Repo", "task": "make", "inputs": {"count": 2}, "timing": {"every": "hourly", "minute": 5}}

    # Act
    created = http.post("/schedules", json=body)
    path = f"/schedules/{created.json()['schedule_id']}"
    paused = http.patch(path, json={"enabled": False}).json()
    changed = http.patch(path, json={"timing": {"every": "daily", "at": "07:00"}, "enabled": True}).json()
    listed, one = http.get("/schedules").json(), http.get(path).json()
    deleted = http.delete(path)

    # Assert
    assert created.status_code == 201
    assert (created.json()["next_run_at"], created.json()["problem"]) == ("2027-01-05T05:05:00.000+00:00", "")
    assert (paused["enabled"], paused["next_run_at"], paused["inputs"]) == (False, None, {"count": 2})
    assert (changed["when"], changed["next_run_at"]) == ("daily at 07:00", "2027-01-05T07:00:00.000+00:00")
    assert listed == [one] == [changed]
    assert (deleted.status_code, http.get(path).status_code) == (204, 404)


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"repo": "Nope"}, 404),
        ({"task": "nope"}, 404),
        ({"inputs": {}}, 422),
        ({"timing": {"every": "daily"}}, 422),
        ({"timing": {"every": "daily", "at": "06:00", "cron": "* * * * *"}}, 422),
        ({"extra": 1}, 422),
    ],
)
def test_api_refuses_what_doesnt_fit(app: tasks.App, change: dict[str, Any], status: int) -> None:
    # Arrange
    body = {"repo": "Tool-Repo", "task": "make", "inputs": {"count": 2}, "timing": {"every": "daily", "at": "06:00"}}

    # Act
    response = TestClient(api.create_app(app)).post("/schedules", json={**body, **change})

    # Assert
    assert response.status_code == status
    assert tasks.schedules(app) == []


def test_api_schedules_need_the_token(tmp_path: Path) -> None:
    # Arrange
    app = make_app(tmp_path, server={"api_token": "test-token"})
    http = TestClient(api.create_app(app))

    # Act / Assert
    assert {http.get("/schedules").status_code, http.delete("/schedules/1").status_code} == {401}


# Console


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    clear_app_environment(monkeypatch)
    onboard_tool_repo(tmp_path)
    return make_config_dir(tmp_path)


def cli(config_dir: Path, *args: str) -> int:
    return console.main(["--config-dir", str(config_dir), "schedules", *args])


def listed(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    capsys.readouterr()
    assert cli(config_dir, "list", "--json") == EXIT_OK
    loaded = json.loads(capsys.readouterr().out)
    assert isinstance(loaded, list)
    return loaded


def test_console_add_edit_pause_resume_and_delete(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    codes = [
        cli(
            config_dir, "add", "Tool-Repo", "make", "--every", "weekly", "--day", "mon", "--day", "fri",
            "--at", "06:30", "-p", "count=2", "-p", "code=0", "--dry-run",
        )
    ]  # fmt: skip
    [added] = listed(config_dir, capsys)
    number = str(added["schedule_id"])
    codes.append(cli(config_dir, "edit", number, "--at", "07:00", "-p", "count=5", "--no-dry-run"))
    codes.append(cli(config_dir, "pause", number))
    [edited] = listed(config_dir, capsys)
    codes.append(cli(config_dir, "edit", number, "--every", "hourly", "--minute", "10", "--params", '{"count": 1}'))
    codes.append(cli(config_dir, "resume", number))
    [resumed] = listed(config_dir, capsys)
    codes.append(cli(config_dir, "delete", number))

    # Assert
    assert set(codes) == {EXIT_OK}
    assert (added["when"], added["dry_run"], added["enabled"]) == ("weekly on Mon, Fri at 06:30", True, True)
    assert (edited["when"], edited["dry_run"], edited["enabled"]) == ("weekly on Mon, Fri at 07:00", False, False)
    assert edited["inputs"] == {"count": 5, "code": 0}
    assert (resumed["when"], resumed["inputs"], resumed["enabled"]) == ("hourly at minute 10", {"count": 1}, True)
    assert listed(config_dir, capsys) == []


def test_console_list_says_whats_wrong_and_that_no_worker_runs(
    config_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    assert cli(config_dir, "add", "Tool-Repo", "make", "--every", "daily", "--at", "06:00", "-p", "count=1") == EXIT_OK
    write_repo(tmp_path / "repos" / "Tool-Repo", "{broken")
    capsys.readouterr()

    # Act
    code = cli(config_dir, "list")

    # Assert
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "Tool-Repo make  daily at 06:00" in out
    assert "problem   Tool-Repo's manifest can't be used" in out
    assert "No worker is running, so schedules queue nothing" in out


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (["add", "Tool-Repo", "make", "--every", "daily", "-p", "count=1"], EXIT_FAILED, "daily needs at"),
        (["add", "Tool-Repo", "make", "--every", "daily", "--at", "06:00"], EXIT_FAILED, "'count' is a required"),
        (["add", "Nope", "make", "--every", "daily", "--at", "06:00"], EXIT_FAILED, "No onboarded repository"),
        (["pause", "7"], EXIT_FAILED, "No schedule 7"),
        (["delete", "7"], EXIT_FAILED, "No schedule 7"),
    ],
)
def test_console_refuses_what_doesnt_fit(
    config_dir: Path, capsys: pytest.CaptureFixture[str], args: list[str], code: int, message: str
) -> None:
    assert cli(config_dir, *args) == code
    assert message in capsys.readouterr().err


def test_console_edit_needs_a_change(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    assert cli(config_dir, "add", "Tool-Repo", "make", "--every", "daily", "--at", "06:00", "-p", "count=1") == EXIT_OK
    [added] = listed(config_dir, capsys)

    # Act / Assert
    assert cli(config_dir, "edit", str(added["schedule_id"])) == 2
    assert "say what to change" in capsys.readouterr().err
