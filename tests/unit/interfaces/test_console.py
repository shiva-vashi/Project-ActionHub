"""Tests for the console interface, through console.main() as the project-action-hub script calls it."""

import io
import json
from pathlib import Path

import pytest

from helpers.alerts import DISCORD_URL, SECRET, FakeSender, alerts_environ
from helpers.app import clear_app_environment, dead_run, make_config_dir, running_worker, use_registry, write_output
from helpers.engine import build_registry
from helpers.repos import manifest, onboard_tool_repo, repo_entry, write_contract_dir, write_repo
from project_action_hub import tasks
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import EXIT_BUSY, EXIT_CANCELLED, EXIT_FAILED, EXIT_OK, RunRecord, RunStatus
from project_action_hub.interfaces import console
from project_action_hub.interfaces.console.params import parse_params
from project_action_hub.interfaces.console.printing import command_line
from project_action_hub.interfaces.console.queue_commands import exit_code_of
from project_action_hub.tasks import maintenance
from project_action_hub.tasks.app import internals


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    clear_app_environment(monkeypatch)
    return make_config_dir(tmp_path)


def cli(config_dir: Path, *args: str) -> int:
    return console.main(["--config-dir", str(config_dir), *args])


def runs_json(config_dir: Path, capsys: pytest.CaptureFixture[str], *args: str) -> list[dict[str, object]]:
    capsys.readouterr()
    assert cli(config_dir, *args, "--json") == EXIT_OK
    loaded = json.loads(capsys.readouterr().out)
    assert isinstance(loaded, list)
    return loaded


def queued_id(config_dir: Path, capsys: pytest.CaptureFixture[str], *args: str) -> str:
    capsys.readouterr()
    assert cli(config_dir, "run", "greet", *args) == EXIT_OK
    return capsys.readouterr().out.split()[1]


def test_help_and_no_command_exit_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    help_code = console.main(["--help"])
    out = capsys.readouterr().out

    # Assert
    assert help_code == EXIT_OK
    assert "worker" in out
    assert "run-claimed" not in out  # hidden
    assert console.main([]) != EXIT_OK


def test_repos_lists_repositories_and_their_tasks(
    config_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange: hub.contract_dir is "contract", relative to the project folder (the config folder's parent)
    root = write_repo(tmp_path / "video-maker", manifest())
    write_contract_dir(config_dir.parent / "contract", [repo_entry(root)])

    # Act
    code = cli(config_dir, "repos")

    # Assert
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "Video-Maker" in out
    assert "Makes and uploads videos." in out
    assert "create-playlist" in out


def test_repos_broken_manifest_shows_problems_and_fails(
    config_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    root = tmp_path / "video-maker"
    root.mkdir()
    write_contract_dir(config_dir.parent / "contract", [repo_entry(root)])

    # Act
    code = cli(config_dir, "repos")

    # Assert
    out = capsys.readouterr().out
    assert code == EXIT_FAILED
    assert "manifest can't be used:" in out
    assert "doesn't exist" in out


def test_repos_json_prints_every_field(config_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    document = manifest()
    document["tasks"][0].update(timeout_seconds=600, retry={"safe": True})
    root = write_repo(tmp_path / "video-maker", document)
    write_contract_dir(config_dir.parent / "contract", [repo_entry(root)])

    # Act
    code = cli(config_dir, "repos", "--json")

    # Assert
    loaded = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert loaded[0]["name"] == "Video-Maker"
    assert loaded[0]["problems"] == []
    assert [(task["name"], task["timeout_seconds"], task["retry"]) for task in loaded[0]["tasks"]] == [
        ("create-playlist", 600, {"safe": True, "max_attempts": None}),
        ("status", None, {"safe": False, "max_attempts": None}),
    ]


def test_repos_without_contract_folder_fails(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "repos")

    # Assert
    assert code == EXIT_FAILED
    assert "contract validator" in capsys.readouterr().err


def test_tasks_lists_inputs_and_flags(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "tasks")

    # Assert
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "greet" in out
    assert "inputs: name; dry-run" in out
    assert "repo-task" not in out


def test_run_queues_and_prints_the_run_id(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    run_id = queued_id(config_dir, capsys, "-p", "name=Ada", "--priority", "4")

    # Assert
    queued = runs_json(config_dir, capsys, "queue")
    assert [(r["run_id"], r["priority"], r["params"]) for r in queued] == [(run_id, 4, {"name": "Ada"})]
    assert queued[0]["source"] == "console"


def test_run_now_runs_here_and_exits_with_the_run_s_code(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "run", "greet", "--now", "--params", '{"name": "Ada"}')

    # Assert
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "SUCCEEDED" in out
    assert 'result: {"greeting": "hello Ada"}' in out


def test_run_now_with_slots_busy_stays_queued(
    config_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(tasks, "run_here", lambda _app, _run_id: EXIT_BUSY)

    # Act
    code = cli(config_dir, "run", "greet", "--now")

    # Assert
    assert code == EXIT_BUSY
    assert "stays queued for a worker" in capsys.readouterr().out


def test_run_wait_timeout_without_worker_is_busy(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "run", "greet", "--wait", "--timeout", "0.1")

    # Assert
    assert code == EXIT_BUSY
    assert "still queued after 0.1 s" in capsys.readouterr().out


def test_run_wait_finished_run_prints_its_result(
    config_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: stand in for a worker by running it here while "waiting"
    def wait_for(app: tasks.App, run_id: str, *, timeout: float | None = None) -> RunRecord:
        tasks.run_here(app, run_id)
        return app.queue.get(run_id)

    monkeypatch.setattr(tasks, "wait_for", wait_for)

    # Act
    code = cli(config_dir, "run", "greet", "--wait")

    # Assert
    assert code == EXIT_OK
    assert "result:" in capsys.readouterr().out


def test_run_now_and_wait_together_is_a_usage_error(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "run", "greet", "--now", "--wait")

    # Assert
    assert code == 2  # click's usage error
    assert "choose --now or --wait" in capsys.readouterr().err


def test_run_invalid_inputs_print_one_error_line(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "run", "greet", "-p", "unknown=1")

    # Assert
    assert code == EXIT_FAILED
    assert capsys.readouterr().err.startswith("Error: Invalid inputs for greet: unknown:")


def test_run_each_scope_queues_one_run_per_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    clear_app_environment(monkeypatch)
    folder = make_config_dir(tmp_path)
    for scope in ("alpha", "beta"):
        (folder / "scopes" / f"{scope}.json").parent.mkdir(exist_ok=True)
        (folder / "scopes" / f"{scope}.json").write_text("{}", encoding="utf-8")
    use_registry(monkeypatch, build_registry())

    # Act
    code = cli(folder, "run", "per-scope", "--scope", "alpha", "--scope", "beta")

    # Assert
    assert code == EXIT_OK
    assert [r["scope"] for r in runs_json(folder, capsys, "queue")] == ["alpha", "beta"]


@pytest.mark.parametrize(
    ("params_json", "pairs", "expected"),
    [
        (
            None,
            ["n=3", "name=plain", "flag=true", "items=[1,2]"],
            {"n": 3, "name": "plain", "flag": True, "items": [1, 2]},
        ),
        ('{"a": 1, "b": 2}', ["b=9"], {"a": 1, "b": 9}),
    ],
)
def test_parse_params_json_then_pairs(params_json: str | None, pairs: list[str], expected: dict[str, object]) -> None:
    assert parse_params(params_json, pairs) == expected


@pytest.mark.parametrize(
    ("params_json", "pairs", "message"),
    [("{bad", [], "not JSON"), ("[1]", [], "must be a JSON object"), (None, ["novalue"], "isn't key=value")],
)
def test_parse_params_bad_input_is_a_usage_error(params_json: str | None, pairs: list[str], message: str) -> None:
    import typer  # noqa: PLC0415

    with pytest.raises(typer.BadParameter, match=message):
        parse_params(params_json, pairs)


def test_show_prints_details_and_steps(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    cli(config_dir, "run", "greet", "--now")
    run_id = capsys.readouterr().out.split("Queued ")[1].split()[0]

    # Act
    text_code = cli(config_dir, "show", run_id)
    text = capsys.readouterr().out
    cli(config_dir, "show", run_id, "--json")
    shown = json.loads(capsys.readouterr().out)

    # Assert
    assert text_code == EXIT_OK
    assert "step 1 write succeeded" in text
    assert "tracking" in text
    assert [s["name"] for s in shown["steps"]] == ["write"]


def test_run_repo_queues_a_repo_task_run(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    onboard_tool_repo(config_dir.parent)

    # Act
    code = cli(config_dir, "run-repo", "Tool-Repo", "make", "-p", "count=2", "--dry-run", "--priority", "3")

    # Assert
    assert code == EXIT_OK
    assert "(Tool-Repo make)" in capsys.readouterr().out
    queued = runs_json(config_dir, capsys, "queue")
    assert [(r["task"], r["params"], r["dry_run"], r["priority"]) for r in queued] == [
        ("repo-task", {"repo": "Tool-Repo", "task": "make", "inputs": {"count": 2}}, True, 3)
    ]


def test_run_repo_now_runs_the_command_and_show_prints_its_progress(
    config_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    onboard_tool_repo(config_dir.parent)

    # Act
    code = cli(config_dir, "run-repo", "Tool-Repo", "make", "--params", '{"count": 2}', "--now")
    out = capsys.readouterr().out
    run_id = out.split("Queued ")[1].split()[0]
    cli(config_dir, "show", run_id)
    text = capsys.readouterr().out
    cli(config_dir, "show", run_id, "--json")
    shown = json.loads(capsys.readouterr().out)

    # Assert
    assert code == EXIT_OK
    assert "progress: 2/2 done" in out
    assert "repo      Tool-Repo make (attempt 1) outcome=succeeded exit=0" in text
    assert "item succeeded Item 1 (item-1)" in text
    assert "INFO    dry_run=False" in text
    assert shown["progress"]["done"] == 2
    assert [i["item_id"] for i in shown["progress"]["items"]] == ["item-0", "item-1"]


def test_run_repo_now_failing_task_exits_failed(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    onboard_tool_repo(config_dir.parent)

    # Act
    code = cli(config_dir, "run-repo", "Tool-Repo", "make", "-p", "count=1", "-p", "code=5", "--now")

    # Assert
    assert code == EXIT_FAILED
    assert "[repo_invalid_input] Tool-Repo make exited with code 5" in capsys.readouterr().out


def test_run_repo_wait_without_worker_is_busy(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    onboard_tool_repo(config_dir.parent)

    # Act
    code = cli(config_dir, "run-repo", "Tool-Repo", "hello", "--wait", "--timeout", "0.1")

    # Assert
    assert code == EXIT_BUSY
    assert "still queued after 0.1 s" in capsys.readouterr().out


def test_run_repo_bad_request_prints_one_error_line(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    onboard_tool_repo(config_dir.parent)

    # Act
    bad_input = cli(config_dir, "run-repo", "Tool-Repo", "make", "-p", "count=x")
    both = cli(config_dir, "run-repo", "Tool-Repo", "make", "--now", "--wait")

    # Assert
    assert bad_input == EXIT_FAILED
    assert both == 2
    err = capsys.readouterr().err
    assert "Error: Invalid inputs for Tool-Repo make: count: 'x' is not of type 'integer'" in err
    assert "choose --now or --wait" in err


def test_show_non_repo_run_has_no_progress(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    run_id = queued_id(config_dir, capsys)

    # Act
    cli(config_dir, "show", run_id, "--json")

    # Assert
    assert json.loads(capsys.readouterr().out)["progress"] is None


def test_runs_lists_history_with_filters(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    first = queued_id(config_dir, capsys)
    queued_id(config_dir, capsys)
    cli(config_dir, "cancel", first)

    # Act
    cancelled = runs_json(config_dir, capsys, "runs", "--status", "cancelled")
    capsys.readouterr()
    cli(config_dir, "runs", "--task", "nothing")

    # Assert
    assert [r["run_id"] for r in cancelled] == [first]
    assert capsys.readouterr().out.strip() == "No runs"


def test_cancel_running_run_reports_the_request(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    run_id = queued_id(config_dir, capsys)
    app = tasks.open_app(config_dir=config_dir, environ={}, configure_logs=False)
    internals(app).engine.store.claim(run_id, worker_id="w", host="h")

    # Act
    code = cli(config_dir, "cancel", run_id)

    # Assert
    assert code == EXIT_OK
    assert "asked to cancel" in capsys.readouterr().out


def test_priority_changes_a_queued_run(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    run_id = queued_id(config_dir, capsys)

    # Act
    code = cli(config_dir, "priority", run_id, "7")

    # Assert
    assert code == EXIT_OK
    assert "priority=7" in capsys.readouterr().out


def test_unknown_run_is_an_error(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli(config_dir, "show", "run-missing") == EXIT_FAILED
    assert "No run 'run-missing'" in capsys.readouterr().err


def test_config_show_lists_values_and_sources(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "config", "show")

    # Assert
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert out.startswith("environment: dev")
    assert "server.api_token = ***  (configs/config.json)" in out


def test_bad_environment_or_tracking_id_is_refused(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    bad_env = console.main(["--env", "qa", "--config-dir", str(config_dir), "queue"])
    bad_id = console.main(["--tracking-id", "has space", "queue"])

    # Assert
    assert bad_env == EXIT_FAILED
    assert bad_id == 2
    assert "--tracking-id" in capsys.readouterr().err


def test_db_backup_writes_a_copy(config_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "db", "backup", str(tmp_path / "backup.db"))

    # Assert
    assert code == EXIT_OK
    assert (tmp_path / "backup.db").is_file()
    assert "Backed up to" in capsys.readouterr().out


def test_worker_stops_on_ctrl_c(
    config_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    def interrupted(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(tasks, "run_worker", interrupted)
    monkeypatch.setattr("signal.signal", lambda *_: None)

    # Act
    code = cli(config_dir, "worker")

    # Assert
    assert code == EXIT_OK
    assert "Worker stopped" in capsys.readouterr().out


def test_run_claimed_returns_the_run_s_exit_code(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(tasks, "run_claimed", lambda _run_id: EXIT_CANCELLED)

    # Act / Assert
    assert cli(config_dir, "run-claimed", "run-1") == EXIT_CANCELLED


def test_aborted_command_exits_failed(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import typer  # noqa: PLC0415

    def abort(*args: object, **kwargs: object) -> None:
        raise typer.Abort

    monkeypatch.setattr(tasks, "read_config", abort)
    assert cli(config_dir, "config", "show") == EXIT_FAILED


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (RunStatus.SUCCEEDED, EXIT_OK),
        (RunStatus.FAILED, EXIT_FAILED),
        (RunStatus.CANCELLED, EXIT_CANCELLED),
        (RunStatus.RUNNING, EXIT_BUSY),
    ],
)
def test_exit_code_of_maps_status(status: RunStatus, code: int, tmp_path: Path) -> None:
    from dataclasses import replace  # noqa: PLC0415

    from helpers.app import make_app  # noqa: PLC0415
    from helpers.engine import submit  # noqa: PLC0415

    record = submit(internals(make_app(tmp_path)).engine, "greet")
    assert exit_code_of(replace(record, status=status)) == code


@pytest.mark.parametrize(
    ("windows", "expected"),
    [
        pytest.param(True, r"""C:\Tools\uv.exe run "my file.txt" "say \"hi\"" it's""", id="windows"),
        pytest.param(False, r"""'C:\Tools\uv.exe' run 'my file.txt' 'say "hi"' 'it'"'"'s'""", id="posix"),
    ],
)
def test_command_line_quotes_for_the_platform(*, windows: bool, expected: str) -> None:
    # Arrange
    argv = [r"C:\Tools\uv.exe", "run", "my file.txt", 'say "hi"', "it's"]

    # Act
    line = command_line(argv, windows=windows)

    # Assert
    assert line == expected


def test_command_line_defaults_to_this_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    argv = ["a b", "c"]
    monkeypatch.setattr("sys.platform", "win32")
    on_windows = command_line(argv)
    monkeypatch.setattr("sys.platform", "linux")

    # Act
    on_linux = command_line(argv)

    # Assert
    assert (on_windows, on_linux) == ('"a b" c', "'a b' c")


# output


def repo_run_id(config_dir: Path, capsys: pytest.CaptureFixture[str], **files: bytes) -> str:
    """The ID of a queued run of the tool repository, with `files` (stdout, stderr) as its output so far."""
    onboard_tool_repo(config_dir.parent)
    assert cli(config_dir, "run-repo", "Tool-Repo", "make", "-p", "count=1") == EXIT_OK
    run_id = capsys.readouterr().out.split()[1]
    write_output(tasks.open_app(config_dir=config_dir, configure_logs=False), run_id, **files)
    return run_id


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param([], "one\ntwo\nthree\n", id="everything"),
        pytest.param(["--tail", "2"], "two\nthree\n", id="tail"),
        pytest.param(["--stderr"], "oops\n\n", id="stderr"),
        pytest.param(["--stderr", "--tail", "9"], "oops\n\n", id="stderr-tail"),
    ],
)
def test_output_prints_the_chosen_stream(
    config_dir: Path, capsys: pytest.CaptureFixture[str], options: list[str], expected: str
) -> None:
    # Arrange: the last line of stdout has no line break yet, stderr ends in a lone carriage return
    run_id = repo_run_id(config_dir, capsys, stdout=b"one\r\ntwo\r\nthree", stderr=b"oops\n\r")

    # Act
    code = cli(config_dir, "output", run_id, *options)

    # Assert
    assert code == EXIT_OK
    assert capsys.readouterr().out == expected


def test_output_empty_file_prints_nothing(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    run_id = repo_run_id(config_dir, capsys, stdout=b"")

    # Act
    codes = [cli(config_dir, "output", run_id, *options) for options in ([], ["--tail", "5"])]

    # Assert
    assert codes == [EXIT_OK, EXIT_OK]
    assert capsys.readouterr().out == ""


def test_output_on_a_cp1252_terminal_escapes_what_it_cant_show(
    config_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    run_id = repo_run_id(config_dir, capsys, stdout="é ✓ 日\n".encode() + b"\xff\n")
    written = io.BytesIO()
    terminal = io.TextIOWrapper(written, encoding="cp1252", newline="\r\n")
    monkeypatch.setattr("sys.stdout", terminal)

    # Act
    code = cli(config_dir, "output", run_id)
    terminal.flush()

    # Assert
    assert code == EXIT_OK
    assert written.getvalue().decode("cp1252") == "é \\u2713 \\u65e5\r\n\\ufffd\r\n"


def test_output_that_doesnt_exist_fails_with_one_line(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    waiting = repo_run_id(config_dir, capsys)
    other = queued_id(config_dir, capsys)

    # Act
    codes = [cli(config_dir, "output", run_id) for run_id in ("run-nope", waiting, other)]

    # Assert
    assert codes == [EXIT_FAILED] * 3
    assert capsys.readouterr().err.splitlines() == [
        "Error: No run 'run-nope'",
        f"Error: Run {waiting} has no stdout file",
        f"Error: Run {other} isn't a repository task run, so it has no output files",
    ]


def test_queue_says_whether_a_worker_is_running(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    app = tasks.open_app(config_dir=config_dir, configure_logs=False)

    # Act
    cli(config_dir, "queue")
    without = capsys.readouterr().out
    with running_worker(app):
        cli(config_dir, "queue")
    with_one = capsys.readouterr().out

    # Assert
    assert f"No worker is running, so queued runs don't start. Start one with: {tasks.worker_command(app)}" in without
    assert "Workers running: 1" in with_one
    assert runs_json(config_dir, capsys, "queue") == []  # the JSON is still only the runs


@pytest.mark.parametrize("command", ["runs", "show"])
def test_dead_run_is_printed_as_abandoned(config_dir: Path, capsys: pytest.CaptureFixture[str], command: str) -> None:
    # Arrange
    app = tasks.open_app(config_dir=config_dir, configure_logs=False)
    run_id = dead_run(app, app.queue.submit("greet", ctx=LogContext.start()))

    # Act
    cli(config_dir, command, *([run_id] if command == "show" else []))

    # Assert
    out = capsys.readouterr().out
    assert run_id in out
    assert "FAILED" in out
    assert "[abandoned]" in out


# Alerts


def test_alerts_test_none_enabled_is_refused(config_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli(config_dir, "alerts", "test")

    # Assert
    assert code == EXIT_FAILED
    assert "No alerts are enabled" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "expected", "said"),
    [("", EXIT_OK, "discord: sent\n"), ("the service answered HTTP 404", EXIT_FAILED, "discord: failed: the service")],
)
def test_alerts_test_reports_the_outcome_without_the_url(  # noqa: PLR0913, PLR0917 - two fixtures and three parameters
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: str,
    expected: int,
    said: str,
) -> None:
    # Arrange
    sender = FakeSender(error)
    monkeypatch.setattr(maintenance, "build_webhook_sender", lambda: sender)
    for name, value in alerts_environ("discord").items():
        monkeypatch.setenv(name, value)

    # Act
    code = cli(config_dir, "alerts", "test")

    # Assert
    captured = capsys.readouterr()
    assert (code, sender.urls) == (expected, [DISCORD_URL])
    assert captured.out.startswith(said)
    assert SECRET not in captured.out + captured.err
