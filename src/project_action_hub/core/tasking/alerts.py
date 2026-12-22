"""The alert outbox (run_alerts): which finished runs still need an alert sent, and to which webhook service.

RunStore.finish() writes the rows in the transaction that records a run's end, so whichever process records it, an
alert is queued exactly once and survives that process. Sending is someone else's job (ops.alerts): it claims an alert,
sends it, then reports back. A claim moves the alert's next try on, so two senders never hold the same one, and the
alert of a sender that died is tried again. That can send it twice, when the sender died between sending and saying so.
"""

import json
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from project_action_hub.core.clock import Clock, to_iso
from project_action_hub.core.config import AlertsSettings
from project_action_hub.core.db import connect, transaction
from project_action_hub.core.tasking.models import RunRecord, RunStatus

MAX_TRIES = 6
RETRY_SECONDS = 60.0  # wait after the first failed try; four times as long after each later one: 5.7 hours in all
CLAIM_SECONDS = 300.0  # far longer than one try takes, so only a dead sender's claim runs out
KEEP_SECONDS = 86400.0  # an alert older than this is dropped, so a worker started after days sends no burst

WANTED = "service IN (SELECT value FROM json_each(?))"


@dataclass(frozen=True)
class AlertRules:
    """Which ends get an alert, and which services it goes to. By default: none."""

    services: tuple[str, ...] = ()
    statuses: frozenset[RunStatus] = frozenset()

    @classmethod
    def of(cls, settings: AlertsSettings) -> AlertRules:
        statuses = {RunStatus.FAILED, RunStatus.SUCCEEDED} if settings.on_success else {RunStatus.FAILED}
        return cls(services=settings.services, statuses=frozenset(statuses))

    def queue(self, conn: sqlite3.Connection, run_id: str, status: RunStatus, now: str) -> None:
        """Queue the alerts of a run that just ended, in the caller's transaction."""
        if status in self.statuses:
            conn.executemany(
                "INSERT INTO run_alerts (run_id, service, created_at, next_try_at) VALUES (?, ?, ?, ?)",
                [(run_id, service, now, now) for service in self.services],
            )


@dataclass(frozen=True)
class RunAlert:
    """A claimed alert: the run it's about, and which try this is."""

    run: RunRecord
    service: str
    tries: int


class AlertOutbox:
    def __init__(self, path: Path, clock: Clock) -> None:
        self.path = path
        self.clock = clock

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.path)) as conn:
            yield conn

    def _after(self, seconds: float) -> str:
        return to_iso(self.clock.now() + timedelta(seconds=seconds))

    def due(self, services: Collection[str]) -> bool:
        """Whether an alert for one of `services` can be tried now. Only reads, so it's cheap to ask often."""
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT 1 FROM run_alerts WHERE next_try_at <= ? AND {WANTED} LIMIT 1",  # noqa: S608 - constant
                (self._after(0), json.dumps(list(services))),
            ).fetchone()
        return row is not None

    def drop_stale(self, services: Collection[str]) -> list[tuple[str, str]]:
        """Delete alerts that are too old, or whose sender died at the last try. Returns their (run ID, service)."""
        with self._connect() as conn:
            rows = conn.execute(
                f"DELETE FROM run_alerts WHERE next_try_at <= ? AND {WANTED} AND (created_at < ? OR tries >= ?)"  # noqa: S608 - constant
                " RETURNING run_id, service",
                (self._after(0), json.dumps(list(services)), self._after(-KEEP_SECONDS), MAX_TRIES),
            ).fetchall()
        return [(row["run_id"], row["service"]) for row in rows]

    def claim(self, services: Collection[str]) -> RunAlert | None:
        """Take the oldest alert that can be tried now, counting the try. None when there is none."""
        with self._connect() as conn, transaction(conn, immediate=True):
            rows = conn.execute(
                "UPDATE run_alerts SET tries = tries + 1, next_try_at = ? WHERE rowid ="  # noqa: S608 - constant
                f" (SELECT rowid FROM run_alerts WHERE next_try_at <= ? AND {WANTED}"
                " ORDER BY created_at, rowid LIMIT 1) RETURNING *",
                (self._after(CLAIM_SECONDS), self._after(0), json.dumps(list(services))),
            ).fetchall()
            if not rows:
                return None
            alert = rows[0]
            run = conn.execute("SELECT * FROM task_runs WHERE run_id = ?", (alert["run_id"],)).fetchone()
        return RunAlert(run=RunRecord.from_row(run), service=alert["service"], tries=alert["tries"])

    def sent(self, alert: RunAlert) -> None:
        """The alert was sent: it's done."""
        self._delete(alert)

    def failed(self, alert: RunAlert) -> bool:
        """The try failed: try again later, or give up after MAX_TRIES. Returns whether it will be tried again."""
        if alert.tries >= MAX_TRIES:
            self._delete(alert)
            return False
        with self._connect() as conn:
            conn.execute(
                "UPDATE run_alerts SET next_try_at = ? WHERE run_id = ? AND service = ? AND tries = ?",
                (self._after(RETRY_SECONDS * 4 ** (alert.tries - 1)), alert.run.run_id, alert.service, alert.tries),
            )
        return True

    def _delete(self, alert: RunAlert) -> None:
        # `tries` tells this claim from a later one.
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM run_alerts WHERE run_id = ? AND service = ? AND tries = ?",
                (alert.run.run_id, alert.service, alert.tries),
            )
