"""Reading runs and steps from their tables: the one place that knows how a row becomes a record.

A feature's own store reads runs through these too, with its own connection, so only the core knows task_runs' columns:

    runs_by_id()        the runs with the given IDs
    latest_runs()       a task's latest runs with the given text inputs
    last_run_each()     a task's latest run for each value of one input

The last two need an index on the task and those inputs, which the feature creates in its migrations. SQLite uses such
an index only when the query spells its expressions as the index does: `task = '<task>'` and
`json_extract(params, '$.<input>')`.
"""

import json
import sqlite3
from collections.abc import Collection, Mapping, Sequence

from project_action_hub.core.tasking.models import RunRecord, RunStatus, StepRecord, StepStatus

NEWEST_FIRST = "created_at DESC, rowid DESC"


def run_record(row: sqlite3.Row) -> RunRecord:
    """A row of task_runs."""
    return RunRecord(
        run_id=row["run_id"],
        task=row["task"],
        params=json.loads(row["params"]),
        scope=row["scope"],
        tracking_id=row["tracking_id"],
        source=row["source"],
        priority=row["priority"],
        status=RunStatus(row["status"]),
        exclusive=bool(row["exclusive"]),
        lock_key=row["lock_key"],
        dry_run=bool(row["dry_run"]),
        attempt=row["attempt"],
        max_attempts=row["max_attempts"],
        not_before=row["not_before"],
        cancel_requested=bool(row["cancel_requested"]),
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        worker_id=row["worker_id"],
        host=row["host"],
        pid=row["pid"],
        exit_code=row["exit_code"],
        error_code=row["error_code"],
        error_message=row["error_message"],
        result=json.loads(row["result"]) if row["result"] is not None else None,
    )


def step_record(row: sqlite3.Row) -> StepRecord:
    """A row of task_steps."""
    return StepRecord(
        run_id=row["run_id"],
        seq=row["seq"],
        attempt=row["attempt"],
        name=row["name"],
        status=StepStatus(row["status"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        duration_ms=row["duration_ms"],
        error_code=row["error_code"],
        error_message=row["error_message"],
    )


def runs_by_id(conn: sqlite3.Connection, run_ids: Collection[str]) -> dict[str, RunRecord]:
    """Run ID → its run, without those that aren't stored any more."""
    rows = conn.execute(
        "SELECT * FROM task_runs WHERE run_id IN (SELECT value FROM json_each(?))", (json.dumps(list(run_ids)),)
    )
    return {row["run_id"]: run_record(row) for row in rows}


def latest_runs(
    conn: sqlite3.Connection,
    task: str,
    inputs: Mapping[str, str],
    *,
    statuses: Collection[RunStatus] = (),
    limit: int,
) -> list[RunRecord]:
    """The latest runs of `task` with these text inputs, newest first. With `statuses`, only runs with one of them."""
    clauses, args = [_is_task(task), *(f"{_input(name)} = ?" for name in inputs)], [*inputs.values()]
    if statuses:
        clauses.append(f"status IN ({', '.join('?' * len(statuses))})")
        args.extend(str(status) for status in statuses)
    rows = conn.execute(
        f"SELECT * FROM task_runs WHERE {' AND '.join(clauses)} ORDER BY {NEWEST_FIRST} LIMIT ?",  # noqa: S608 - names are checked
        (*args, limit),
    )
    return [run_record(row) for row in rows]


def last_run_each(
    conn: sqlite3.Connection, task: str, name: str, values: Sequence[str], inputs: Mapping[str, str]
) -> dict[str, RunRecord]:
    """Value → the latest run of `task` whose input `name` has it, among those with the text inputs `inputs`. A value
    without runs is left out. One query, with one index lookup per value."""
    match = " AND ".join(
        [_is_task(task), *(f"{_input(other)} = ?" for other in inputs), f"{_input(name)} = wanted.value"]
    )
    rows = conn.execute(
        "SELECT task_runs.* FROM json_each(?) AS wanted JOIN task_runs ON task_runs.rowid ="  # noqa: S608 - names are checked
        f" (SELECT rowid FROM task_runs WHERE {match} ORDER BY {NEWEST_FIRST} LIMIT 1)",
        (json.dumps(list(values)), *inputs.values()),
    )
    runs = [run_record(row) for row in rows]
    return {run.params[name]: run for run in runs}


def _is_task(task: str) -> str:
    return f"task = '{_checked(task)}'"


def _input(name: str) -> str:
    return f"json_extract(params, '$.{_checked(name)}')"


def _checked(name: str) -> str:
    """`name`, which goes into the query itself so an index can match it: only a plain name may."""
    if not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError(f"{name!r} can't be used in a query: use letters, digits, - and _")
    return name
