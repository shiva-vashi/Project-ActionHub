"""Queueing the runs that are due, from the worker.

The worker's loop calls ScheduleQueuer.tick() at each pass. When a schedule is due it starts a thread that deals with
every due one and ends, so reading the repositories never holds up the loop. For each due schedule:

    more than CATCH_UP late         skipped, so a worker started after a while never runs what was missed long ago.
                                    Of several times missed, only the latest counts: at most one run per schedule
    previous run not finished       skipped
    can't be queued any more        skipped: its repository, task or inputs no longer fit
    repositories can't be read      left due and tried again, until it's more than CATCH_UP late
    otherwise                       a run is queued

One schedule's failure never stops another's, or the worker.
"""

import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from project_action_hub.core.clock import to_iso
from project_action_hub.core.exceptions import AppError
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import AlongWith, RunRecord
from project_action_hub.ops.schedules.store import DueTimeTakenError, Schedule, ScheduleStore, Skip, SkipKind

CATCH_UP = timedelta(hours=1)  # a run is queued at most this long after its time
RETRY_SECONDS = 30.0  # between tries to read repositories that can't be read


@dataclass
class ScheduleQueuer:
    store: ScheduleStore
    refresh: Callable[[], object]  # reads the repositories again; raises when they can't be read
    queue: Callable[[Schedule, LogContext, AlongWith], RunRecord]  # an AppError when the schedule can't be queued
    log: LogContext
    _retry_at: datetime | None = None
    _stopping: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def tick(self) -> None:
        """Start queueing the due runs in the background, unless that's still going. Never waits or raises."""
        if self._stopping.is_set() or (self._thread is not None and self._thread.is_alive()):
            return
        try:
            due = self.store.any_due()
        except sqlite3.Error as exc:
            self.log.warning(f"Couldn't check for due schedules: {exc}", "schedule.check")
            return
        if due:
            self._thread = threading.Thread(target=self._queue_in_background, name="schedules", daemon=True)
            self._thread.start()

    def stop(self, wait_seconds: float) -> None:
        """Start no more, and give the schedule being dealt with up to `wait_seconds`. The rest stay due."""
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(wait_seconds)

    def queue_due(self) -> None:
        """Deal with every schedule that's due, one after another."""
        fresh = False  # the repositories are read once per pass, and only when a run is to be queued
        for schedule in self.store.due():
            if self._stopping.is_set():
                return
            log = LogContext.start()  # a scheduled run is a request of its own, with its own tracking ID
            try:
                now = self.store.clock.now()
                if self._skip_late_or_busy(schedule, now, log):
                    continue
                if not fresh and not (fresh := self._refresh(now)):
                    continue
                self._queue(schedule, now, log)
            except DueTimeTakenError as exc:
                log.debug(str(exc), "schedule.taken")
            except sqlite3.Error as exc:
                log.warning(f"Schedule {schedule.schedule_id}: {exc}; trying again", "schedule.queue")

    def _skip_late_or_busy(self, schedule: Schedule, now: datetime, log: LogContext) -> bool:
        """Deal with a due time that queues nothing whatever the repositories say. False when it may queue a run."""
        clock, timing = self.store.clock, schedule.timing
        latest = timing.latest_at(now, clock.local)
        if to_iso(latest) < (schedule.next_run_at or ""):
            # The computer's time zone changed since the time was stored, so it's not a due time any more.
            self.store.move_on(schedule, timing.next_after(now, clock.local))
            return True
        if now - latest > CATCH_UP:
            hours = CATCH_UP / timedelta(hours=1)
            reason = f"no worker could queue it within {hours:g} hour{'' if hours == 1 else 's'} of that time"
            self._skip(schedule, now, Skip(to_iso(latest), SkipKind.MISSED, reason), log)
            return True
        previous = schedule.last_run
        if previous is not None and not previous.finished:
            reason = f"its previous run, {previous.run_id}, was still {previous.status}"
            self._skip(schedule, now, Skip(to_iso(latest), SkipKind.PREVIOUS_RUN, reason), log)
            return True
        return False

    def _refresh(self, now: datetime) -> bool:
        """Read the repositories again, so a changed manifest counts. False when that fails, or failed a moment ago."""
        if self._retry_at is not None and now < self._retry_at:
            return False
        try:
            self.refresh()
        except Exception as exc:  # RepoCatalogError, or whatever a broken contract folder raises
            self._retry_at = now + timedelta(seconds=RETRY_SECONDS)
            self.log.warning(
                f"The runs that are due wait, because the repositories can't be read: {exc}", "schedule.wait"
            )
            return False
        self._retry_at = None
        return True

    def _queue(self, schedule: Schedule, now: datetime, log: LogContext) -> None:
        clock, timing = self.store.clock, schedule.timing
        following = timing.next_after(now, clock.local)

        def claim(conn: sqlite3.Connection, run_id: str) -> None:
            self.store.claim(conn, run_id, schedule, following)

        try:
            self.queue(schedule, log, claim)
        except DueTimeTakenError, sqlite3.Error:
            raise
        except Exception as exc:  # the request doesn't fit any more, or a bug it runs into: the others go on
            if not isinstance(exc, AppError):
                log.error(f"Schedule {schedule.schedule_id}: {type(exc).__name__}", "schedule.queue", exc=exc)
            reason = str(exc) or type(exc).__name__
            skipped = Skip(to_iso(timing.latest_at(now, clock.local)), SkipKind.INVALID, reason)
            self._skip(schedule, now, skipped, log)

    def _skip(self, schedule: Schedule, now: datetime, skipped: Skip, log: LogContext) -> None:
        if self.store.skip(schedule, schedule.timing.next_after(now, self.store.clock.local), skipped):
            log.warning(
                f"Schedule {schedule.schedule_id} ({schedule.repo} {schedule.task}) queued nothing for {skipped.at}:"
                f" {skipped.reason}",
                "schedule.skipped",
            )

    def _queue_in_background(self) -> None:
        try:
            self.queue_due()
        except Exception as exc:  # a database failure or a bug: what's due stays due, and is tried again
            self.log.error(f"Queueing schedules stopped ({type(exc).__name__})", "schedule.queue", exc=exc)
