---
title: Tasks
last_updated: 2026-12-22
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

A run that ends as `failed` can send a message to Discord or Slack: see [Alerts](alerts.md).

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
however it ends, so a crash or a kill never leaves a stale lock and no lock depends on a process ID. On Windows the release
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

Next to its run lock, a run's process keeps `runs/<run_id>.pids`: one line per program it's running, such as a
repository's command, while that program runs. It isn't a lock. Whoever ends the run in place of its process reads it,
to kill those programs: see [Stopping a run by force](#stopping-a-run-by-force) and
[Abandoned runs and orphans](#abandoned-runs-and-orphans).

The system reuses process IDs, so a line holds the program's process ID and what tells that process apart from any
other: the time it was created on Windows, the boot and the time it started on Linux.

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

A run whose process can't be started ends as `failed` and isn't retried: error code `dependency_missing` when the
operating system refused to start it, `unknown` for any other error. Its slots are freed, the worker logs the error
(`task.launch`) and carries on with the other runs.

A scope's config is loaded like the app's own: environment variables and the caller's overrides win over the scope's file
([Configuration](../reference/configuration.md#layers)). The child gets the worker's environment variables, but not
overrides given to the worker in code; a `--now` run, which starts no child, keeps both.

## Retries and timeouts

- A failure whose error code is **retryable** (`timeout`, `connection`, `rate_limited`, `http_5xx`) is queued again
  while attempts are left: after `tasks.retry_backoff_seconds × 2^(attempt − 1)` seconds. Attempts are
  `tasks.max_attempts`, or the task's own `max_attempts`.
- A run that runs longer than its timeout (the task's `timeout_seconds`, else `tasks.timeout_seconds`; 0 = none) is
  stopped by force (see below) and retried the same way, with error code `timeout`.
- A repository's task follows its own manifest instead: it is **not** run again after a timeout, a failure or a crash
  unless the manifest says that's safe ([Repository tasks](#repository-tasks)).

## Cancelling

- A **queued** run is cancelled at once.
- A **running** run is asked to stop: it raises `TaskCancelledError` at its next `ctx.step()` or
  `ctx.check_cancelled()` and ends `cancelled`. If it is still running `tasks.cancel_grace_seconds` later, the worker
  stops it by force.
- A finished run can't be cancelled.

## Stopping a run by force

When a run passes its timeout, or is still running after the cancel grace period, the worker:

1. Kills the run's process, so it can't record an end of its own.
2. Kills every program listed in its `runs/<run_id>.pids` that still runs, with every process each one started
   (`taskkill /T /F` on Windows; on Linux and macOS, the program's own process group), waits up to 5 seconds for it to
   end, then deletes the file. A process that only got the program's ID is left alone.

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
- Before a run is recorded `abandoned`, the programs its process left running, such as a repository's command, are
  killed, with every process they started. Its lock key is freed only then, so the repository's next `exclusive` task
  doesn't start beside the old one.
- Only a process that is certainly the recorded program is killed: its ID and its creation time must both match. When
  the creation time can't be compared, the process is left running and a warning (`task.kill_programs`) names its ID, so
  check it yourself. That happens for a run started by an older version, on macOS, and when the process can't be opened,
  for example because it runs as another user. A program that doesn't end within 5 seconds gets a warning too. The run
  is recorded either way.
- While one process kills a run's programs, the others still show the run as `running`.

## Housekeeping

Every hour the worker removes:

- finished runs (and their steps) older than `tasks.history_keep_days`;
- the output folders of runs that are gone (see below);
- run log files older than `logging.retention_days`;
- run and worker lock files untouched for a day and not held: a starting worker's file is new, so it's never removed;
- pids files of ended runs, after killing any program in them that still runs, by the same rules as for an
  [abandoned run](#abandoned-runs-and-orphans).

A run's output folder is `<output_dir>/<run_id>/`. Other things in `output_dir` are left alone: a folder is deleted only
when all of this holds:

- it's directly in `output_dir`, and is a real folder, not a symlink or a junction;
- its name is exactly a run ID as ActionHub makes them, such as `run-20260101-101500-0a1b2c3d`;
- the database has no run with that ID;
- nothing in it changed in the last `tasks.history_keep_days` days.

A link inside such a folder is removed without touching what it points to. When Windows refuses to delete a file because
it's in use, the folder is tried again an hour later. To keep a run's output, copy it elsewhere or rename its folder.

Two cases to know about:

- **Scopes:** only the worker's own `output_dir` is cleaned. When a scope's config sets another one, delete the old
  folders there yourself. The repository tasks don't use scopes.
- **A shared `output_dir`:** give each `metadata_dir` its own `output_dir`. A worker doesn't know the runs of another
  database, so it would delete their folders after its own `history_keep_days`.

## Tables

| Table | One row per |
|---|---|
| `task_runs` | run: task, params, scope, tracking ID, priority, lock key, status, attempt, times, worker, PID, exit code, error, result |
| `task_steps` | step of an attempt: name, status, start and finish times, error |
| `run_alerts` | [alert](alerts.md) waiting to be sent, for a run and a service: when the run ended, tries, next try. The row is deleted once the alert is sent, given up or dropped, or with its run |
| `repo_runs` | repository task run (latest attempt): repository, task, command line, done and total, reported outcome, exit code, outcome |
| `repo_run_items` | item a repository task run worked on: name, status, times, error |
| `repo_run_logs` | line for the run's page: the events' messages and errors, and what ActionHub noticed |
| `schedules` | [schedule](schedules.md): repository, task, inputs, dry run, times, next run (none while paused), last run, last skipped time and why |

The `repo_*` tables come from the `repo_tasks` migrations (`src/project_action_hub/ops/repo_tasks/migrations/`) and
are deleted with their run. `repo_runs` has a run's row only once its command starts, so a repository's latest runs
are looked up in `task_runs`, by the repository and task in its `params`. The same migrations index those:
`ix_task_runs_repo` (repository, created) and `ix_task_runs_repo_task` (repository, task, created), both for
`repo-task` runs only. `schedules` comes from the `schedules` migrations (`src/project_action_hub/ops/schedules/migrations/`)
and keeps its rows when housekeeping deletes their runs.

Migrations are numbered SQL files in `src/project_action_hub/core/db/migrations/`, applied in order at startup; a feature
with its own tables adds its own folder to `MIGRATIONS` in `tasks/declarations.py` (see
[Adding a task](../template/adding-a-task.md)).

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
- `repo-task` turns the worker's own timeout off: the run enforces the timeout itself, so it can kill the repository's
  command and every process it started before it ends. The limit is the task's `timeout_seconds` in its manifest, else
  `tasks.timeout_seconds`, and counts from the command's start. A cancel is seen within a fraction of a second
  and stops the command the same way.
- Once the command has started, only a task whose manifest declares `retry.safe` is run again after a timeout, a failure
  or a crash. A `busy` exit is always retried while attempts are left. See
  [Timeout and retry](../reference/task-contract.md#timeout-and-retry).
- A [schedule](schedules.md) queues them through the same call, with the source `schedule:<id>`.
- How the run ends follows the command's exit code; see
  [Task contract](../reference/task-contract.md#running-a-repository-task).

## Declaring a task

```python
from pydantic import BaseModel

from project_action_hub.core.tasking import TaskContext
from project_action_hub.tasks.declarations import REGISTRY  # in tasks/declarations.py itself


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

Declare tasks in `src/project_action_hub/tasks/declarations.py`: the function only wires services (from `bootstrap`) to
an ops feature, as `repo-task` does with `ops/repo_tasks/`. Options on `task(...)`: `needs_scope`, `exclusive`,
`supports_dry_run`, `priority` (the default when the caller gives none), `max_attempts` and `timeout_seconds` (override the `tasks` settings). Pass the step's `log` to everything the
step calls, so their events carry the run's IDs.
[Adding a task](../template/adding-a-task.md) walks through a whole feature.
