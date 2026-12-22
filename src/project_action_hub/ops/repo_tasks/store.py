"""RepoRunStore: a repository task run's progress in SQLite (repo_runs, repo_run_items, repo_run_logs).

The run's own process writes it as events arrive; any interface reads it with get(). It holds the latest attempt: a
new attempt starts it afresh. Rows go when their run is deleted (ON DELETE CASCADE).

It also finds the runs of a repository or of one of its tasks: runs(), last_by_repo() and last_by_task(). Those read
task_runs, which has a run from the moment it's queued; repo_runs has none until the run's command starts.
"""

import json
import sqlite3
from collections.abc import Collection, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from project_action_hub.core.clock import Clock, to_iso
from project_action_hub.core.db import connect, transaction
from project_action_hub.core.tasking import RunRecord, RunStatus
from project_action_hub.ops.repo_tasks.events import Event, EventEntry, EventProblem

APP, HUB = "app", "hub"  # where a log line came from

REPO_TASK = "repo-task"  # the registered task that runs every repository task
# These match the indexes of migration 0002 word for word, so SQLite uses them.
IS_REPO_TASK = f"task = '{REPO_TASK}'"
REPO, TASK = "json_extract(params, '$.repo')", "json_extract(params, '$.task')"
NEWEST_FIRST = "created_at DESC, rowid DESC"


@dataclass(frozen=True)
class RepoRunItem:
    item_id: str
    name: str
    status: str
    started_at: str | None
    finished_at: str | None
    error_message: str | None


@dataclass(frozen=True)
class RepoRunLog:
    time: str
    level: str
    source: str
    message: str


@dataclass(frozen=True)
class RepoRunProgress:
    run_id: str
    repo: str
    task: str
    attempt: int
    argv: list[str]
    done: int | None
    total: int | None
    reported_outcome: str | None
    exit_code: int | None
    outcome: str | None
    started_at: str
    updated_at: str
    items: list[RepoRunItem]
    logs: list[RepoRunLog]

    def describe(self) -> str:
        """How far it got, as one short phrase: "3/10 done", "3 done", or "no progress yet"."""
        if self.done is None:
            return "no progress yet"
        return f"{self.done}/{self.total} done" if self.total is not None else f"{self.done} done"


def is_repo_task(run: RunRecord) -> bool:
    """Whether the run is a repository task's: IS_REPO_TASK, for a run already read."""
    return run.task == REPO_TASK


def run_title(run: RunRecord) -> str:
    """What the run ran: the repository and its task, or the app's own task with its scope."""
    if is_repo_task(run):
        return f"{run.params.get('repo', '?')} {run.params.get('task', '?')}"
    return f"{run.task} {run.scope}".rstrip()


class RepoRunStore:
    def __init__(self, path: Path, clock: Clock) -> None:
        self.path = path
        self.clock = clock

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.path)) as conn:
            yield conn

    def _now(self) -> str:
        return to_iso(self.clock.now())

    def start(self, run_id: str, *, attempt: int, repo: str, task: str, argv: Sequence[str]) -> None:
        """Start the run's progress afresh for `attempt`."""
        now = self._now()
        with self._connect() as conn, transaction(conn):
            conn.execute("DELETE FROM repo_run_items WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM repo_run_logs WHERE run_id = ?", (run_id,))
            conn.execute(
                "INSERT OR REPLACE INTO repo_runs (run_id, repo, task, attempt, argv, started_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run_id, repo, task, attempt, json.dumps(list(argv)), now, now),
            )

    def log(self, run_id: str, level: str, message: str, *, source: str = HUB) -> None:
        with self._connect() as conn:
            self._log(conn, run_id, self._now(), level, source, message)

    def apply(self, run_id: str, entries: Sequence[EventEntry]) -> None:
        """Record what `entries` say, in their order: an event's progress, items, reported outcome, messages and
        errors; a problem as a warning of the hub's."""
        if not entries:
            return
        with self._connect() as conn, transaction(conn):
            for entry in entries:
                if isinstance(entry, EventProblem):
                    self._log(conn, run_id, self._now(), "warning", HUB, entry.message)
                else:
                    self._apply(conn, run_id, entry)
            conn.execute("UPDATE repo_runs SET updated_at = ? WHERE run_id = ?", (self._now(), run_id))

    def _apply(self, conn: sqlite3.Connection, run_id: str, event: Event) -> None:
        time, kind = event["time"], event["event"]
        progress = event.get("progress")
        if progress is not None:
            conn.execute(
                "UPDATE repo_runs SET done = ?, total = ? WHERE run_id = ?",
                (progress["done"], progress.get("total"), run_id),
            )
        item = event.get("item")
        error = (event.get("error") or {}).get("message")
        if kind == "item.started" and item is not None:
            self._item(conn, run_id, item, status="running", started_at=time)
        elif kind == "item.finished" and item is not None:
            self._item(conn, run_id, item, status=item["status"], finished_at=time, error=error)
        elif kind == "run.finished":
            conn.execute("UPDATE repo_runs SET reported_outcome = ? WHERE run_id = ?", (event["outcome"], run_id))
        if "message" in event:
            self._log(conn, run_id, time, event.get("level", "info"), APP, event["message"])
        if error and item is None:
            self._log(conn, run_id, time, "error", APP, error)

    def _item(  # noqa: PLR0913 - one keyword per column the caller sets
        self,
        conn: sqlite3.Connection,
        run_id: str,
        item: dict[str, Any],
        *,
        status: str,
        started_at: str | None = None,
        finished_at: str | None = None,
        error: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO repo_run_items (run_id, item_id, seq, name, status, started_at, finished_at, error_message)"
            " VALUES (?, ?, (SELECT COUNT(*) + 1 FROM repo_run_items WHERE run_id = ?), ?, ?, ?, ?, ?)"
            " ON CONFLICT (run_id, item_id) DO UPDATE SET name = excluded.name, status = excluded.status,"
            " started_at = COALESCE(excluded.started_at, started_at),"
            " finished_at = COALESCE(excluded.finished_at, finished_at),"
            " error_message = COALESCE(excluded.error_message, error_message)",
            (run_id, item["id"], run_id, item["name"], status, started_at, finished_at, error),
        )

    @staticmethod
    def _log(conn: sqlite3.Connection, run_id: str, time: str, level: str, source: str, message: str) -> None:  # noqa: PLR0913, PLR0917 - one per column
        conn.execute(
            "INSERT INTO repo_run_logs (run_id, time, level, source, message) VALUES (?, ?, ?, ?, ?)",
            (run_id, time, level, source, message),
        )

    def finish(self, run_id: str, *, exit_code: int | None, outcome: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE repo_runs SET exit_code = ?, outcome = ?, updated_at = ? WHERE run_id = ?",
                (exit_code, outcome, self._now(), run_id),
            )

    def get(self, run_id: str, *, log_limit: int | None = None) -> RepoRunProgress | None:
        """The run's progress, or None when it isn't a repository task run or hasn't started. With `log_limit`,
        only the latest log lines."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM repo_runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            items = conn.execute("SELECT * FROM repo_run_items WHERE run_id = ? ORDER BY seq", (run_id,)).fetchall()
            logs = conn.execute(
                "SELECT * FROM (SELECT * FROM repo_run_logs WHERE run_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id",
                (run_id, -1 if log_limit is None else log_limit),
            ).fetchall()
        return RepoRunProgress(
            run_id=row["run_id"],
            repo=row["repo"],
            task=row["task"],
            attempt=row["attempt"],
            argv=json.loads(row["argv"]),
            done=row["done"],
            total=row["total"],
            reported_outcome=row["reported_outcome"],
            exit_code=row["exit_code"],
            outcome=row["outcome"],
            started_at=row["started_at"],
            updated_at=row["updated_at"],
            items=[
                RepoRunItem(
                    item_id=item["item_id"],
                    name=item["name"],
                    status=item["status"],
                    started_at=item["started_at"],
                    finished_at=item["finished_at"],
                    error_message=item["error_message"],
                )
                for item in items
            ],
            logs=[
                RepoRunLog(time=log["time"], level=log["level"], source=log["source"], message=log["message"])
                for log in logs
            ],
        )

    # The runs of a repository

    def runs(
        self, repo: str, task: str | None = None, *, statuses: Collection[RunStatus] = (), limit: int
    ) -> list[RunRecord]:
        """The latest runs of the repository `repo`, or of its task `task`, newest first. With `statuses`, only runs
        with one of them."""
        clauses, args = [IS_REPO_TASK, f"{REPO} = ?"], [repo]
        if task is not None:
            clauses.append(f"{TASK} = ?")
            args.append(task)
        if statuses:
            clauses.append(f"status IN ({', '.join('?' * len(statuses))})")
            args.extend(str(status) for status in statuses)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM task_runs WHERE {' AND '.join(clauses)} ORDER BY {NEWEST_FIRST} LIMIT ?",  # noqa: S608 - fixed clauses
                (*args, limit),
            ).fetchall()
        return [RunRecord.from_row(row) for row in rows]

    def last_by_repo(self, repos: Sequence[str]) -> dict[str, RunRecord]:
        """Each repository's latest run; one without runs is left out."""
        return {run.params["repo"]: run for run in self._last(f"{REPO} = wanted.value", repos)}

    def last_by_task(self, repo: str, tasks: Sequence[str]) -> dict[str, RunRecord]:
        """The latest run of each of the repository's `tasks`; one without runs is left out."""
        return {run.params["task"]: run for run in self._last(f"{REPO} = ? AND {TASK} = wanted.value", tasks, repo)}

    def _last(self, match: str, names: Sequence[str], *args: str) -> list[RunRecord]:
        """The latest run `match` finds for each of `names`: one query, with one index lookup per name."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT task_runs.* FROM json_each(?) AS wanted JOIN task_runs ON task_runs.rowid ="  # noqa: S608 - constants
                f" (SELECT rowid FROM task_runs WHERE {IS_REPO_TASK} AND {match} ORDER BY {NEWEST_FIRST} LIMIT 1)",
                (json.dumps(list(names)), *args),
            ).fetchall()
        return [RunRecord.from_row(row) for row in rows]
