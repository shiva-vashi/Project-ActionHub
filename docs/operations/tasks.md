---
title: Tasks
last_updated: 2026-12-21
---

# Tasks

[Docs](../INDEX.md) › Operations › Tasks

Work runs as **task runs**. A caller queues a run; a **worker** (the dispatcher, `src/project_action_hub/core/tasking/`)
starts it in its own process when a lock slot is free, watches it, and records how it ended. Runs and their steps are
kept in SQLite (`<metadata_dir>/app.db`), so the queue and the history survive restarts.

## Run statuses

| Status | Meaning |
|---|---|
| `queued` | waiting for a slot, for its lock key, or for its retry time (`not_before`) |
| `running` | claimed by a worker; its process is executing it |
| `succeeded` | the task returned; its return value is the run's `result` |
| `failed` | the task raised a non-retryable error, ran out of attempts, timed out on its last attempt, or was abandoned |
| `cancelled` | cancelled while queued, stopped at a step after a cancel, or terminated after the cancel grace period |

`error_code` on a finished run uses the codes in [Logging](logging.md#error-codes), plus `cancelled` and
`abandoned`.

## Order and slots

- The next run is the queued, ready run with the **highest priority**, then the **oldest**, then the first queued.
- `tasks.max_concurrent` lock slots limit how many runs execute at once. A normal run takes one slot; an
  **exclusive** task takes all of them, so nothing runs beside it.
- When the next run can't get its slots, the runs behind it **wait too** (head-of-line blocking): an exclusive run
  is never starved by a stream of small ones.
- Runs with the same **lock key** never run at once. A queued run whose key a running run holds isn't claimed: it
  takes no slot, and the runs behind it **pass it**. Runs of one key start in the usual order. A run holds its key
  only while it is `running`, so a retry waiting for its time leaves the key free. Repository tasks use this
  ([Repository tasks](#repository-tasks)).
- `tasks.rate_limit_per_minute` (0 = no limit) caps how many runs start in any 60 seconds.
- `tasks.lock_enabled: false` turns the slots off: every ready run starts at once. Lock keys still apply.

## Locks

OS file locks under `<metadata_dir>/locks/`. The operating system releases a lock when the process holding it ends,
however it ends, so a crash or a kill never leaves a stale lock and nothing checks process IDs. On Windows the release
happens asynchronously, within milliseconds of the process ending.

| File | Held by | Tells |
|---|---|---|
| `slots/slot-<n>.lock` | the worker, for each child it runs | how many slots are free |
| `runs/<run_id>.lock` | the run's own process | whether a running run is still alive |
| `workers/<worker_id>.lock` | a worker while it lives; a console `--now` run too, with an ID starting `console-` | whether its running runs are orphans, and how many workers are running (without the `console-` ones) |
| `migrate.lock` | whoever applies schema migrations | that only one process migrates at a time |
| `repos/<repo>.lock` | a repository task run of an `exclusive` task | that one exclusive task of the repository runs at a time |

Looking at a lock takes it for a moment, shared, so any number of processes can look at once. A process taking a worker
or run lock at that moment is refused, so it tries again for up to 5 seconds.

Next to its run lock, a run's process keeps `runs/<run_id>.pids`: the process ID of each program it's running, such
as a repository's command, while that program runs. It isn't a lock. The worker reads it when it stops the run by
force (see [Stopping a run by force](#stopping-a-run-by-force)).

## One process per run

The worker launches one child process per run and passes it the run ID. The child takes the run lock, loads the
config (with the run's scope, if any), writes the run's own log files (see [Logging](logging.md#per-run-log-files))
and executes the task. Its exit code:

| Code | Meaning |
|---|---|
| `0` | succeeded |
| `1` | failed, or will be retried |
| `2` | crashed before it could record a result |
| `3` | busy: the run is not claimed, already finished, or another process is executing it |
| `4` | cancelled |

## Retries and timeouts

- A failure whose error code is **retryable** (`timeout`, `connection`, `rate_limited`, `http_5xx`) is queued again
  while attempts are left: after `tasks.retry_backoff_seconds × 2^(attempt − 1)` seconds. Attempts are
  `tasks.max_attempts`, or the task's own `max_attempts`.
- A run that runs longer than its timeout (the task's `timeout_seconds`, else `tasks.timeout_seconds`; 0 = none) is
  stopped by force (see below) and retried the same way, with error code `timeout`.

## Cancelling

- A **queued** run is cancelled at once.
- A **running** run is asked to stop: it raises `TaskCancelledError` at its next `ctx.step()` or
  `ctx.check_cancelled()` and ends `cancelled`. If it is still running `tasks.cancel_grace_seconds` later, the worker
  stops it by force.
- A finished run can't be cancelled.

## Stopping a run by force

When a run passes its timeout, or is still running after the cancel grace period, the worker:

1. Kills the run's process, so it can't record an end of its own.
2. Kills every program listed in its `runs/<run_id>.pids`, with every process each one started (`taskkill /T /F` on
   Windows; on Linux and macOS, the program's own process group), then deletes the file.

The run's process can't stop those programs itself once it is killed, so without step 2 a repository's command would
keep running.

## Abandoned runs and orphans

- A child that exits without recording a result (killed, `os._exit`, a crash in the interpreter) is recorded
  `failed` with error code `abandoned`.
- When a worker dies, its running runs are **orphans**. If the run's process is still alive (its run lock is held) the
  run keeps its slot and its lock key until it ends; if not, it is recorded `abandoned`, which frees its lock key.
- No worker is needed for that. Every worker checks at each poll, a `--now` run checks before it starts, and the web UI,
  the API and the console check whenever they read runs. Any number of them may check at once: only one records the
  run's end.
- A read gives a run 30 seconds from being claimed for its process to start before it takes the process for gone.
- Recording a run abandoned doesn't stop a repository's command that outlived the run's process.

## Housekeeping

Every hour the worker removes:

- finished runs (and their steps) older than `tasks.history_keep_days`;
- run log files older than `logging.retention_days`;
- run and worker lock files untouched for a day and not held: a starting worker's file is new, so it's never removed;
- pids files whose run lock isn't held: their run's process is gone.

## Tables

| Table | One row per |
|---|---|
| `task_runs` | run: task, params, scope, tracking ID, priority, lock key, status, attempt, times, worker, PID, exit code, error, result |
| `task_steps` | step of an attempt: name, status, start and finish times, error |
| `repo_runs` | repository task run (latest attempt): repository, task, command line, done and total, reported outcome, exit code, outcome |
| `repo_run_items` | item a repository task run worked on: name, status, times, error |
| `repo_run_logs` | line for the run's page: the events' messages and errors, and what ActionHub noticed |

The `repo_*` tables come from the `repo_tasks` migrations (`src/project_action_hub/ops/repo_tasks/migrations/`) and
are deleted with their run. `repo_runs` has a run's row only once its command starts, so a repository's latest runs
are looked up in `task_runs`, by the repository and task in its `params`. The same migrations index those:
`ix_task_runs_repo` (repository, created) and `ix_task_runs_repo_task` (repository, task, created), both for
`repo-task` runs only.

Migrations are numbered SQL files in `src/project_action_hub/core/db/migrations/`, applied in order at startup; a feature
with its own tables adds its own folder to `tasks.MIGRATIONS` (see [Adding a task](../template/adding-a-task.md)).

## Repository tasks

Tasks of the onboarded repositories run as the one registered task `repo-task`, whose inputs are
`{"repo": ..., "task": ..., "inputs": {...}}`. Queue them with `tasks.queue_repo_task()` (the console's `run-repo`,
the web UI's task forms and the API's `POST /repos/{repo}/tasks/{task}`), which checks the request against the
repository's manifest first. `repo-task` is internal: `tasks` and the API's `GET /tasks` don't list it, and queueing
it by name is refused. They follow the statuses, slots, retries and
cancelling above, with these differences:

- A repository task takes one slot. Runs of the repository's `exclusive` tasks share a lock key, `repo:<name>`: while
  one runs, the others stay queued and other repositories' runs pass them.
- As a backstop, an `exclusive` task's run also takes the repository's run lock (`locks/repos/<repo>.lock`). It waits
  for that lock only when the lock key didn't keep the runs apart, such as for a run queued before lock keys existed,
  and checks for a cancel and its timeout meanwhile.
- `repo-task` turns the worker's own timeout off: the run enforces `tasks.timeout_seconds` itself, so it can kill the
  repository's command and every process it started before it ends. A cancel is seen within a fraction of a second
  and stops the command the same way.
- How the run ends follows the command's exit code; see
  [Task contract](../reference/task-contract.md#running-a-repository-task).

## Declaring a task

```python
from pydantic import BaseModel

from project_action_hub.core.tasking import TaskContext
from project_action_hub.tasks import REGISTRY  # in src/project_action_hub/tasks.py itself


class ImportParams(BaseModel):
    source: str


@REGISTRY.task("import-orders", params=ImportParams, help="Import orders from a file", supports_dry_run=True)
def import_orders(ctx: TaskContext, params: ImportParams) -> dict[str, int]:
    with ctx.step("read") as log:  # checks for a cancel, records the step, times it
        rows = read_orders(ctx.config, params.source, log)
    with ctx.step("save") as log:
        if not ctx.dry_run:
            save_orders(rows, log)
    return {"rows": len(rows)}
```

Declare tasks in `src/project_action_hub/tasks.py`: the function only wires services (from `bootstrap`) to an ops
feature, as `repo-task` does with `ops/repo_tasks/`. Options on `task(...)`: `needs_scope`, `exclusive`, `supports_dry_run`, `priority` (the default when the caller gives
none), `max_attempts` and `timeout_seconds` (override the `tasks` settings). Pass the step's `log` to everything the
step calls, so their events carry the run's IDs.
[Adding a task](../template/adding-a-task.md) walks through a whole feature.
