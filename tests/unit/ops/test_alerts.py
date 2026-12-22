"""Tests for the alerts feature: what a message says, and sending the queued ones. Nothing is really sent."""

import json
import logging
import sqlite3
import threading
from collections.abc import Mapping
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from helpers.alerts import DISCORD_URL, SECRET, SLACK_SECRET, SLACK_URL, FakeSender, alerts_environ
from helpers.clock import FakeClock
from helpers.config import write_config_dir
from helpers.engine import build_registry, claim, submit
from project_action_hub.core.config import AlertsSettings, load_config
from project_action_hub.core.config.models import WebhookSettings
from project_action_hub.core.logging import LogContext, configure_logging, shutdown_logging
from project_action_hub.core.tasking import AlertOutbox, Dispatcher, Engine, RunRecord, RunStatus, open_engine
from project_action_hub.core.tasking.alerts import MAX_TRIES, RETRY_SECONDS
from project_action_hub.ops.alerts import AlertDelivery, AlertMessage, run_message, send_test, webhook_body
from project_action_hub.ops.alerts.message import EXCERPT_MAX
from project_action_hub.ops.repo_tasks import run_title

LOG = LogContext.start("trk-alerts")


def engine_with(tmp_path: Path, *services: str, **settings: object) -> tuple[Engine, FakeClock]:
    clock = FakeClock()
    environ = alerts_environ(*services, **settings)
    config = load_config(config_dir=write_config_dir(tmp_path), environ=environ)
    return open_engine(config, build_registry(), clock=clock), clock


def delivery(engine: Engine, sender: Any) -> AlertDelivery:
    outbox = AlertOutbox(engine.store.path, engine.clock)
    settings = engine.config.settings.alerts
    return AlertDelivery(outbox=outbox, settings=settings, sender=sender, title_of=run_title, log=LOG)


def failed_run(engine: Engine, clock: FakeClock, *, error: str = "boom", seconds: float = 65) -> RunRecord:
    run = claim(engine, submit(engine, "echo", {"text": "a"}))
    clock.advance(seconds)
    engine.store.finish(run.run_id, RunStatus.FAILED, error_code="unknown", error_message=error)
    return engine.store.get(run.run_id)


def message_of(engine: Engine, run: RunRecord) -> AlertMessage:
    """The run's message with the engine's settings, titled as the app titles it."""
    settings = engine.config.settings.alerts
    return run_message(run, run_title(run), error_excerpt=settings.error_excerpt, base_url=settings.base_url)


def waiting(engine: Engine) -> int:
    with closing(sqlite3.connect(engine.store.path)) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM run_alerts").fetchone()[0])


# The message


def test_run_message_repository_run_names_what_ran_and_how_it_ended(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    run = replace(
        failed_run(engine, clock, seconds=2 * 3600 + 5 * 60 + 7),
        task="repo-task",
        params={"repo": "Video-Maker", "task": "create", "inputs": {"key": "private"}},
        error_code="repo_failed",
    )

    # Act
    message = message_of(engine, run)

    # Assert: no inputs, and no error text unless it's turned on
    assert message == AlertMessage(
        title="Video-Maker create failed",
        facts=(
            ("Status", "failed (repo_failed)"),
            ("Started", "2026-12-12 10:00:00 UTC"),
            ("Duration", "2 h 5 min"),
            ("Run ID", run.run_id),
        ),
    )


@pytest.mark.parametrize(("seconds", "text"), [(0.2, "0 s"), (59, "59 s"), (60, "1 min 0 s"), (3600, "1 h 0 min")])
def test_run_message_duration_reads_naturally(tmp_path: Path, seconds: float, text: str) -> None:
    engine, clock = engine_with(tmp_path, "discord")
    message = message_of(engine, failed_run(engine, clock, seconds=seconds))
    assert dict(message.facts)["Duration"] == text


def test_run_message_dry_run_and_unknown_times_are_said(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    run = replace(failed_run(engine, clock), dry_run=True, started_at=None, scope="north")

    # Act
    message = message_of(engine, run)

    # Assert
    assert message.title == "echo north (dry run) failed"
    assert dict(message.facts)["Started"] == dict(message.facts)["Duration"] == "unknown"


@pytest.mark.parametrize("base_url", ["http://127.0.0.1:8001", "http://127.0.0.1:8001/"])
def test_run_message_base_url_adds_a_link_to_the_run(tmp_path: Path, base_url: str) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord", base_url=base_url)
    run = failed_run(engine, clock)

    # Act
    message = message_of(engine, run)

    # Assert
    assert message.link == f"http://127.0.0.1:8001/runs/{run.run_id}"
    for service in ("discord", "slack"):
        assert message.link in json.dumps(webhook_body(service, message))


def test_run_message_excerpt_when_on_is_cleaned_and_cut(tmp_path: Path) -> None:
    # Arrange: terminal colours, a null, a right-to-left override and far too much text
    engine, clock = engine_with(tmp_path, "discord", error_excerpt=True)
    run = failed_run(engine, clock, error="\x1b[31mline 1\x1b[0m\r\nline\x00 2\u202e\t" + "x" * 5000)

    # Act
    excerpt = message_of(engine, run).excerpt

    # Assert
    assert excerpt.startswith("line 1\nline 2 xxx")
    assert excerpt.endswith("x…")
    assert len(excerpt) == EXCERPT_MAX


def test_run_message_title_is_cleaned_and_cut(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    run = failed_run(engine, clock)

    # Act
    title = run_message(run, "\x1b[31mred\x1b[0m\n" + "x" * 200, error_excerpt=False, base_url="").title

    # Assert
    assert title == "red " + "x" * 95 + "… failed"


def test_discord_body_untrusted_text_mentions_nobody_and_stays_in_its_code_block() -> None:
    # Arrange
    message = AlertMessage(title="a_b [x](y) failed", excerpt="@everyone <@1> ``` out")

    # Act
    body = webhook_body("discord", message)

    # Assert
    assert body["allowed_mentions"] == {"parse": []}
    embed = body["embeds"][0]
    assert embed["title"] == r"a\_b \[x\]\(y\) failed"
    assert embed["description"] == "```\n@everyone <@1> ''' out\n```"
    assert "content" not in body  # the only place Discord pings from


def test_slack_body_untrusted_text_is_escaped() -> None:
    # Arrange
    message = AlertMessage(title="<!channel> & co", excerpt="<!here> ``` <https://evil.example|ok>")

    # Act
    text = webhook_body("slack", message)["text"]

    # Assert
    assert text == "*&lt;!channel&gt; &amp; co*\n```\n&lt;!here&gt; ''' &lt;https://evil.example|ok&gt;\n```"


def test_webhook_body_colour_tells_good_news_from_bad() -> None:
    colours = {
        webhook_body("discord", AlertMessage("t", good_news=good))["embeds"][0]["color"] for good in (True, False)
    }
    assert len(colours) == 2


def test_webhook_body_every_service_of_the_settings_has_a_format() -> None:
    # Arrange: turn on every webhook the settings have, so a service added there is covered too
    enabled = WebhookSettings.model_construct(enabled=True, webhook_url=SecretStr("unused"))
    webhooks: dict[str, Any] = {
        name: enabled
        for name, option in AlertsSettings.model_fields.items()
        if isinstance(option.annotation, type) and issubclass(option.annotation, WebhookSettings)
    }
    services = AlertsSettings.model_construct(**webhooks).services

    # Act
    bodies = [webhook_body(service, AlertMessage("title")) for service in services]

    # Assert
    assert set(services) == set(webhooks) >= {"discord", "slack"}
    assert all("title" in json.dumps(body) for body in bodies)


def test_webhook_body_unknown_service_is_refused() -> None:
    with pytest.raises(ValueError, match="No alert format for the service 'teams'; there is one for discord, slack"):
        webhook_body("teams", AlertMessage("title"))


# Sending


def test_send_due_sends_each_service_its_own_message_once(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord", "slack")
    failed_run(engine, clock)
    sender = FakeSender()

    # Act
    for _ in range(3):
        delivery(engine, sender).send_due()

    # Assert
    assert sender.urls == [DISCORD_URL, SLACK_URL]
    assert "embeds" in sender.posts[0][1]
    assert "text" in sender.posts[1][1]


def test_send_due_two_workers_at_once_send_one_alert_per_run(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    runs = {failed_run(engine, clock).run_id for _ in range(10)}
    sender = FakeSender()
    together = threading.Barrier(2)

    def worker() -> None:
        together.wait(10)
        delivery(engine, sender).send_due()

    # Act
    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    # Assert
    texts = [message["embeds"][0]["description"] for _, message in sender.posts]
    assert len(texts) == len(runs)
    assert all(sum(run_id in text for text in texts) == 1 for run_id in runs)


def test_send_due_run_recorded_by_a_process_that_died_is_sent_by_the_next_worker(tmp_path: Path) -> None:
    # Arrange: the end was recorded, and nothing of that process is left but the database
    engine, clock = engine_with(tmp_path, "discord")
    run = failed_run(engine, clock)
    later, _ = engine_with(tmp_path, "discord")
    sender = FakeSender()

    # Act
    delivery(replace(later, clock=clock), sender).send_due()

    # Assert
    assert run.run_id in sender.posts[0][1]["embeds"][0]["description"]
    assert waiting(engine) == 0


def test_send_due_failing_webhook_is_tried_a_few_times_and_leaves_the_run_alone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord", "slack")
    run = failed_run(engine, clock)
    sender = FakeSender("the service answered HTTP 500")

    # Act: far more passes than tries
    with caplog.at_level(logging.INFO):
        for number in range(MAX_TRIES + 3):
            delivery(engine, sender).send_due()
            delivery(engine, sender).send_due()  # again at once: not due yet
            clock.advance(RETRY_SECONDS * 4 ** min(number, MAX_TRIES))

    # Assert
    assert len(sender.posts) == 2 * MAX_TRIES
    assert waiting(engine) == 0
    assert engine.store.get(run.run_id) == run
    assert f"given up after {MAX_TRIES} tries: the service answered HTTP 500" in caplog.text


def test_send_due_one_failing_service_does_not_repeat_the_other(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord", "slack")
    failed_run(engine, clock)

    class SlackDown(FakeSender):
        def post(self, url: str, message: Mapping[str, Any]) -> None:
            self.error = "down" if url == SLACK_URL else ""
            super().post(url, message)

    sender = SlackDown()

    # Act
    delivery(engine, sender).send_due()
    clock.advance(RETRY_SECONDS)
    delivery(engine, sender).send_due()

    # Assert
    assert sender.urls == [DISCORD_URL, SLACK_URL, SLACK_URL]


def test_send_due_old_alerts_are_dropped_not_sent(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    failed_run(engine, clock)
    clock.advance(2 * 86400)
    sender = FakeSender()

    # Act
    delivery(engine, sender).send_due()

    # Assert
    assert (sender.posts, waiting(engine)) == ([], 0)
    assert "The discord alert was dropped" in caplog.text


def test_tick_slow_webhook_does_not_hold_up_the_worker(tmp_path: Path) -> None:
    # Arrange: a webhook that answers only when told to
    engine, clock = engine_with(tmp_path, "discord")
    failed_run(engine, clock)
    posting, answer = threading.Event(), threading.Event()

    class Slow(FakeSender):
        def post(self, url: str, message: Mapping[str, Any]) -> None:
            super().post(url, message)
            posting.set()
            assert answer.wait(30)

    sender = Slow()
    alerts = delivery(engine, sender)
    worker = Dispatcher(engine, launcher=NoLauncher(), log=LOG, on_tick=(alerts.tick,))

    # Act: passes go on while it's being sent
    worker.tick()
    assert posting.wait(30)
    worker.tick()
    worker.tick()
    waiting_meanwhile = waiting(engine)
    answer.set()
    alerts.stop(30)

    # Assert
    assert waiting_meanwhile == 1
    assert (len(sender.posts), waiting(engine)) == (1, 0)


class NoLauncher:
    def launch(self, run: RunRecord) -> Any:
        raise AssertionError("nothing is queued")


def test_stop_leaves_the_alerts_not_started_queued(tmp_path: Path) -> None:
    # Arrange
    engine, clock = engine_with(tmp_path, "discord")
    failed_run(engine, clock)
    sender = FakeSender()
    alerts = delivery(engine, sender)

    # Act
    alerts.stop(0)
    alerts.send_due()

    # Assert
    assert (sender.posts, waiting(engine)) == ([], 1)


def test_tick_alerts_off_never_reads_the_database(tmp_path: Path) -> None:
    # Arrange
    engine, _ = engine_with(tmp_path)
    alerts = delivery(engine, FakeSender())
    alerts.outbox.path = tmp_path / "missing" / "app.db"

    # Act
    alerts.tick()

    # Assert
    assert not alerts.outbox.path.parent.exists()


def test_tick_database_failures_are_logged_not_raised(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Arrange: the table is gone, for the look at each pass and for a sender that's already going
    engine, _ = engine_with(tmp_path, "discord")
    with closing(sqlite3.connect(engine.store.path)) as conn:
        conn.execute("DROP TABLE run_alerts")
    alerts = delivery(engine, FakeSender())

    # Act
    alerts.tick()
    alerts._send_in_background()

    # Assert
    assert "Couldn't check for alerts to send" in caplog.text
    assert "Sending alerts stopped (StorageUnavailableError)" in caplog.text


def test_send_due_logs_never_hold_a_webhook_url(tmp_path: Path) -> None:
    # Arrange: the real log files, at the lowest level, for a sent, a failed and a given-up alert
    engine, clock = engine_with(tmp_path, "discord", "slack")
    settings = engine.config.settings.logging.model_copy(update={"level": "DEBUG"})
    logs = engine.config.paths.logs_dir
    configure_logging(settings, logs)
    failed_run(engine, clock)

    # Act
    try:
        delivery(engine, FakeSender("down")).send_due()
        clock.advance(RETRY_SECONDS)
        delivery(engine, FakeSender()).send_due()
        LOG.info(f"config: {engine.config}")
    finally:
        shutdown_logging()

    # Assert
    written = "".join(path.read_text(encoding="utf-8") for path in logs.iterdir())
    assert "Sent the discord alert" in written
    assert "wasn't sent (try 1): down" in written
    assert SECRET not in written
    assert SLACK_SECRET not in written


def test_send_test_reports_each_service(tmp_path: Path) -> None:
    # Arrange
    engine, _ = engine_with(tmp_path, "discord", "slack")
    webhooks = engine.config.settings.alerts.webhooks
    good, bad = FakeSender(), FakeSender("down")

    # Act
    sent, failed = send_test(webhooks, good), send_test(webhooks, bad)

    # Assert
    assert [(result.service, result.error) for result in sent] == [("discord", ""), ("slack", "")]
    assert [(result.service, result.error) for result in failed] == [("discord", "down"), ("slack", "down")]
    assert good.urls == bad.urls == [DISCORD_URL, SLACK_URL]
