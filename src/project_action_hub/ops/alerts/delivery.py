"""Sending the queued alerts (core.tasking.alerts) from the worker.

The worker's loop calls AlertDelivery.tick() at each pass. When an alert is due it starts a thread that sends every due
one and ends, so a slow or dead webhook never holds up the loop. A failure is logged and tried again later, a few
times; it never touches the run. No log line holds a webhook's URL.
"""

import sqlite3
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import SecretStr

from project_action_hub.core.config import AlertsSettings
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import AlertOutbox, RunAlert, RunRecord
from project_action_hub.ops.alerts.message import AlertMessage, run_message, webhook_body
from project_action_hub.services.webhooks import WebhookError


class WebhookSender(Protocol):
    def post(self, url: str, message: Mapping[str, Any]) -> None:
        """Post `message` as JSON. Raises WebhookError unless the service accepted it."""


@dataclass
class AlertDelivery:
    outbox: AlertOutbox
    settings: AlertsSettings
    sender: WebhookSender
    title_of: Callable[[RunRecord], str]  # what a run ran, in a message's title
    log: LogContext
    _stopping: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def tick(self) -> None:
        """Start sending the due alerts in the background, unless that's still going. Never waits for a webhook."""
        services = self.settings.services
        if not services or (self._thread is not None and self._thread.is_alive()):
            return
        try:
            due = self.outbox.due(services)
        except sqlite3.Error as exc:
            self.log.warning(f"Couldn't check for alerts to send: {exc}", "alert.send")
            return
        if due:
            self._thread = threading.Thread(target=self._send_in_background, name="alerts", daemon=True)
            self._thread.start()

    def stop(self, wait_seconds: float) -> None:
        """Start no more, and give the alert being sent up to `wait_seconds`. The rest stay queued."""
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(wait_seconds)

    def send_due(self) -> None:
        """Send every alert that's due, one after another."""
        webhooks = self.settings.webhooks
        for run_id, service in self.outbox.drop_stale(webhooks):
            self.log.child(run_id=run_id).warning(
                f"The {service} alert was dropped: it's over a day old, or its last try was cut off", "alert.dropped"
            )
        while not self._stopping.is_set():
            alert = self.outbox.claim(webhooks)
            if alert is None:
                return
            self._send(alert, webhooks[alert.service])

    def _send(self, alert: RunAlert, url: SecretStr) -> None:
        run, service = alert.run, alert.service
        log = self.log.child(run_id=run.run_id, task=run.task, tracking_id=run.tracking_id)
        message = run_message(
            run, self.title_of(run), error_excerpt=self.settings.error_excerpt, base_url=self.settings.base_url
        )
        try:
            self.sender.post(url.get_secret_value(), webhook_body(service, message))
        except WebhookError as exc:
            if self.outbox.failed(alert):
                log.warning(f"The {service} alert wasn't sent (try {alert.tries}): {exc}; trying later", "alert.retry")
            else:
                log.error(f"The {service} alert was given up after {alert.tries} tries: {exc}", "alert.failed")
            return
        self.outbox.sent(alert)
        log.info(f"Sent the {service} alert", "alert.sent")

    def _send_in_background(self) -> None:
        try:
            self.send_due()
        except Exception as exc:  # a database failure or a bug: the claim runs out and the alert is tried again
            self.log.error(f"Sending alerts stopped ({type(exc).__name__}); the worker goes on", "alert.send", exc=exc)


@dataclass(frozen=True)
class AlertTestResult:
    """What came of one service's test alert: `error` is empty when it was sent."""

    service: str
    error: str = ""


def send_test(webhooks: Mapping[str, SecretStr], sender: WebhookSender) -> list[AlertTestResult]:
    """Send a test message to each webhook, once."""
    message = AlertMessage(title="ActionHub test alert", facts=(("Status", "alerts work"),), good_news=True)
    results = []
    for service, url in webhooks.items():
        try:
            sender.post(url.get_secret_value(), webhook_body(service, message))
        except WebhookError as exc:
            results.append(AlertTestResult(service, str(exc)))
        else:
            results.append(AlertTestResult(service))
    return results
