---
title: Running the app
last_updated: 2026-12-22
---

# Running the app

[Docs](../INDEX.md) › Operations › Running the app

One command, `project-action-hub` (or `python -m project_action_hub`), reaches every interface. Its first word picks one:

| Command | Starts |
|---|---|
| `project-action-hub <command> ...` | the console (below) |
| `project-action-hub worker` | the worker: starts queued runs until Ctrl+C |
| `project-action-hub api [--host H] [--port P]` | the HTTP API on `server.host:server.api_port` |
| `project-action-hub web [--host H] [--port P]` | the web UI on `server.host:server.web_port` |

Every form takes `--env dev|stage|prod` and `--config-dir <folder>`; without them `APP_ENV` and `APP_CONFIG_DIR`
decide, else `dev` and `./configs` (see [Configuration](../reference/configuration.md)). Where Windows Application
Control blocks the `.venv\Scripts\project-action-hub.exe` launcher, use `uv run python -m project_action_hub ...`.

## Console

| Command | Does |
|---|---|
| `tasks` | list the tasks, their inputs and options |
| `repos [--json]` | list the onboarded repositories and their tasks; a repository whose manifest can't be used shows its problems, and the command exits `1` |
| `run TASK [-p key=value ...] [--params JSON] [--scope S ...] [--priority N] [--dry-run]` | queue a run (one per `--scope`); a `-p` value is JSON when it parses, else text |
| `run TASK ... --now` | queue it and run it in this process now, taking the lock slots here; if they're busy, or another run holds its [lock key](tasks.md#order-and-slots), the run stays queued for a worker |
| `run TASK ... --wait [--timeout S]` | queue it and wait for a worker to finish it |
| `run-repo REPO TASK [-p key=value ...] [--params JSON] [--priority N] [--dry-run] [--now \| --wait [--timeout S]]` | queue a run of an onboarded repository's task (see [Task contract](../reference/task-contract.md#running-a-repository-task)); `--now` and `--wait` work as for `run`, and also print how far it got |
| `runs [--status S] [--task T] [--limit N] [--json]` | recent runs, newest first |
| `queue [--json]` | running runs, then queued runs by priority and age, and how many workers are running; with none, the command that starts one (`--json` prints the runs only) |
| `show RUN_ID [--json]` | one run, its inputs, result and steps; for a repository task, also its command line (quoted as this platform's shell reads it: Windows rules on Windows), progress, items and latest 20 log lines (`--json`: every line, under `progress`) |
| `output RUN_ID [--stderr] [--tail N]` | what a repository task run's command printed so far: its whole standard output, or with `--stderr` its standard error; `--tail N` prints only the last N lines (from at most the last 8 MiB) |
| `cancel RUN_ID` | cancel a queued run; ask a running one to stop at its next step |
| `priority RUN_ID N` | change a queued run's priority |
| `schedules list \| add \| edit \| pause \| resume \| delete` | manage the [schedules](schedules.md) the worker queues runs by |
| `alerts test` | send a test message to every enabled [alert](alerts.md) service now, and print whether each took it; exits `1` when one failed or none is enabled |
| `config show [--scope S]` | every setting, its value (secrets masked) and the file or variable that set it |
| `db backup TARGET` | copy the database (a file, or into an existing folder) while the app runs |

`runs`, `queue`, `show` and `--wait` first record a run whose worker and process are both gone as
[abandoned](tasks.md#abandoned-runs-and-orphans), and kill the command they left running, so none shows as running, and
`--wait` ends instead of waiting for it.

`--tracking-id ID` logs the command under your own tracking ID, to follow one request across systems.

`output` prints a character the terminal's encoding doesn't have as an escape such as `\u2713`. That can happen when you
send it to a file or a pipe on Windows, where Python uses the system's code page: set `PYTHONIOENCODING=utf-8` first to
get every character as it is.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | done; with `--now` / `--wait`, the run succeeded |
| `1` | the run failed, or the command was refused (one `Error:` line on stderr) |
| `2` | bad options or arguments |
| `3` | busy: the slots were taken or another `exclusive` task of the repository was running (`--now`), or the run hadn't finished (`--wait --timeout`) |
| `4` | the run was cancelled |

## Worker

`project-action-hub worker` starts each ready run in its own process (`python -m project_action_hub run-claimed <run_id>`, with
the worker's config folder and environment), within the lock slots. Run as many workers as you like against the same
`metadata_dir`: the slots are shared. Ctrl+C (or SIGTERM) stops starting runs; runs already going keep running and
record their own result. See [Tasks](tasks.md) for statuses, retries, timeouts and cancelling.

The worker also queues the runs of the [schedules](schedules.md) that are due, in the background so its loop never waits
for them. Without a worker nothing is queued.

The worker also sends the [alerts](alerts.md) about runs that failed, if you turned them on. Without a worker they wait,
and are dropped after a day.

To see whether one is running, look at the foot of the web UI's sidebar, run `queue`, or read `workers` in the API's
`GET /health`. All three count the workers that share the `metadata_dir`; a console `--now` run isn't one.

### On a schedule

Use ActionHub's own [schedules](schedules.md): you create them in the web UI, the console or the API, they show their next
and last runs, and they never queue a run while the last one still waits. All they need is a running worker.

A scheduler outside ActionHub can still start a run, by queueing it for the worker or running it in place. Don't schedule
the same job in both places: neither knows about the other, so it would run twice.

    project-action-hub --env prod run-repo "Pdf Extractor" my-task --now

With `--now` the exit code is the run's, so the scheduler sees failures. On Windows,
`scripts/register-scheduled-task.ps1` sets up the Task Scheduler job ([Scripts](#scripts)).

Exit code `3` means the job didn't run the task itself: the lock slots were busy, another `exclusive` task of the
repository was running, or a worker took the run first.
The run isn't lost, so don't make the scheduler retry on `3`: each retry queues another run. Keep a worker running
to pick such runs up; without one they stay queued, one more each time the job is busy. The scheduler doesn't see
how a run left to a worker ends, so check it with `runs` or on the web UI's **Runs** page, or turn on
[alerts](alerts.md).

## API

JSON over HTTP; FastAPI's docs are at `/docs`.

| Call | Does |
|---|---|
| `GET /health` | `status`, `version`, `environment` and `workers`, how many are running (no token needed) |
| `GET /tasks` | the tasks and the JSON schema of their inputs |
| `POST /runs` | queue a run: `{"task", "params", "scope", "priority", "dry_run"}` → `201` and the run |
| `GET /runs?status=&task=&limit=` | recent runs |
| `GET /runs/queue` | running, then queued runs |
| `GET /runs/{run_id}` | the run, its steps and `progress`: a repository task run's progress, else `null` |
| `GET /runs/{run_id}/output/{stdout\|stderr}` | everything a repository task's command printed so far to that stream, as `text/plain` in UTF-8; `404` for any other run, or when there's no such file |
| `POST /runs/{run_id}/cancel` | cancel it |
| `PATCH /runs/{run_id}` | `{"priority": N}` |
| `GET /repos` | the onboarded repositories: `name`, `path`, `ok`, `problems`, and `tasks` with each one's `inputs` schema, `timeout_seconds` and `retry` (see below) |
| `GET /repos/{repo}` | one of them |
| `POST /repos/reload` | read `repos.json` and the manifests again → `{"loaded_at", "repos"}` |
| `POST /repos/{repo}/tasks/{task}` | queue a run of a repository's task: `{"inputs", "priority", "dry_run"}` → `201` and the run |
| `GET`, `POST /schedules`; `GET`, `PATCH`, `DELETE /schedules/{id}` | manage the [schedules](schedules.md#api) |

- **Tracking:** send `X-Tracking-ID` (or `X-Request-ID`) and the request, its run and the run's steps log under it;
  the response returns it in `X-Tracking-ID`. Each request logs one `http.request` event with status and duration.
- **Errors:** `{"error", "detail", "tracking_id"}` with `404` unknown task, run, repository or schedule, or no such output, `409` the
  run's state forbids it, `422` bad input, `503` the repositories can't be read.
- **Timeout and retry:** each task of `GET /repos` (and of `repos --json`) has `timeout_seconds`, `null` when the
  manifest declares none and `tasks.timeout_seconds` applies, and `retry` with `safe` and `max_attempts`, `null` when
  `tasks.max_attempts` applies ([Task contract](../reference/task-contract.md#timeout-and-retry)).
- **Dead runs:** `GET /runs`, `/runs/queue` and `/runs/{run_id}` first record a run whose worker and process are both
  gone as [abandoned](tasks.md#abandoned-runs-and-orphans), and kill the command they left running.
- **Access:** only `Host` headers in `server.allowed_hosts` are served. With `APP__SERVER__API_TOKEN` set, every call
  but `/health` needs `Authorization: Bearer <token>`. The API refuses to listen beyond this machine without a token.

## Web UI

`project-action-hub web` serves a portal with a sidebar (the pages, and each onboarded repository with a green or red
dot) and a light and a dark theme. It follows the system's theme until you pick one with the button at the foot of the
sidebar; the choice is kept in the browser. Above that button, every page says how many workers are running. A click
anywhere on a repository's or a task's card opens it, except on its last run, which opens that run.

| Page | Shows |
|---|---|
| `/` | a card per onboarded repository: whether its manifest is usable, its task count, its problems and its last run. **Reload** reads `repos.json` and the manifests again |
| `/repos/<repo>` | the repository's tasks, grouped by category (tasks without one under *Other*), with badges for exclusive, dry-run and prints-only tasks, and each task's last run |
| `/repos/<repo>/tasks/<task>` | the task's timeout and whether a failed run is run again automatically, then its form, made from its inputs schema (below); **Queue run** queues it and opens its run. Below it, the task's last 5 runs |
| `/repos/<repo>/tasks/<task>/schedule` | the same form with times instead of a priority, to [schedule](schedules.md) the task |
| `/schedules` | every schedule: when it runs, its next run, its last run and any problem, with a **Pause** or **Resume** button (it refreshes every 10 s) |
| `/schedules/<id>` | one schedule, with a form to change it |
| `/runs` | running, queued and recent runs (it refreshes every 10 s), which you can [filter](#finding-runs). When the app has tasks of its own, also a form to queue one with JSON inputs; the page stops refreshing while you fill it in |
| `/runs/<run_id>` | one run with its steps, a cancel button and a priority form; for a repository task, its live progress and output, and [**Run again**](#running-a-task-again) |
| `/runs/<run_id>/output/<stdout or stderr>` | everything a repository task's command printed to that stream, as plain text |

The web UI only queues runs. While no worker is running, the **Runs** page, the page of a queued run and the schedules'
pages say so, with the command that starts one:

```powershell
uv run python -m project_action_hub worker
```

The command shown adds `--env` and `--config-dir` when the web UI uses another environment than `dev` or another config
folder than `./configs`, so the worker reads the same queue.

An error page has the status the [API](#api) answers the same error with, such as `404` for an unknown run and `422` for
bad input.

A task's form has one field per input, required inputs first and marked `*`:

| Input | Field |
|---|---|
| `string` | a text box |
| `integer`, `number` | a number box, with the input's `minimum` and `maximum` |
| `boolean` | a check box; one whose default is `true` is a list of *(default)*, `true` and `false` |
| `array` | a text area, one item per line |
| any with `enum` | a list of its values |

Each field shows the input's description and default. An optional field left empty is left out, so the app's own
default applies. The task's `x-rules` show as notes above the form, and a **Dry run** box appears when the task
supports one. **Priority of this run** is optional: queued runs with a higher number start first, and an empty one
means `0`. Inputs that don't fit the task show the form again with the reason and what you entered.

An input may be called `priority` or `dry_run`: the form posts inputs as `input.<name>`, apart from the run's own
`priority` and `dry_run`.

A repository task's run page shows its progress: a done/total bar, its items with their status and errors, the
latest 200 log lines and, once the command has ended, its outcome and exit code. While the run is queued or running
the page fetches the progress and the output every 2 s (`/runs/<run_id>/progress`), and reloads itself when the run
starts or ends; without JavaScript it refreshes every 5 s. The sidebar's worker count updates with it. If the run's
worker and process both die, the command they left running is killed and the page shows the run as failed, error code
`abandoned`, at one of the next fetches; the step and items it was in show as *not finished*.

Under the progress, **Output** shows the end of the command's standard output and standard error: the last 200 lines of
each, from at most the file's last 64 KiB, with the file's size and a link to all of it as plain text. A stream with
nothing in it is marked *empty*. While the run is going:

- A box scrolled to its end follows the new lines. Scroll up to read and its text stays still until you scroll back
  to the end.
- A stream you closed stays closed, also when the page reloads itself.
- Lines show once the command has written them to its file. Many programs, Python's among them, hold back their
  standard output in blocks when it isn't a terminal, so it can arrive late; standard error usually comes at once.

A retry starts both files afresh, so they hold the latest attempt's output.

Forms are accepted only from the UI's own origin (`Origin` or `Referer` in `server.allowed_hosts`). The UI has no
sign-in, so it only listens on this machine; to reach it from elsewhere, put it behind a reverse proxy that
authenticates.

### Running a task again

**Run again** on a repository task run's page opens the task's form filled in with that run's inputs and dry-run
setting. Nothing is queued until you press **Queue run**, so check it first. The priority isn't carried over. The address
holds only the run's ID (`?from=<run_id>`); the inputs are read from the stored run.

The form names what it couldn't fill in and leaves it out:

- an input the task no longer has;
- a value its field can't hold exactly, such as a choice that is gone, or a text with line breaks or an explicit `false`
  for a check box, which only the console or the API can send;
- the dry run, when the task no longer supports one. Queueing it would then be a real run.

When the run isn't one of that repository's task, the form is empty and says so. The link is missing when the
repository or the task is no longer there.

### Finding runs

The last run on a card, and a task's recent runs, count from the moment a run is queued, so they include runs that are
waiting or never started. Each shows its status and when it began (UTC): queued, started or finished. *No recent
runs* can also mean that they were deleted after `tasks.history_keep_days`.

The **Runs** page can show one repository's runs, one status, or both: `/runs?repo=<repo>&status=<status>`. The page
keeps the filter when it refreshes, and you can bookmark it. With a status chosen, only the table it belongs to shows. A
repository that is no longer onboarded still works in the address. `Recent` lists the latest 25 finished runs, or the
latest 25 that match the filter, however many are queued.

## Scripts

`scripts/` starts the app from the repository root with `uv run --no-sync python -m project_action_hub`, whichever folder
you call them from. Each takes `-Environment dev|stage|prod` (default `dev`) and `-ConfigDir`, and sets `APP_ENV`
(and `APP_CONFIG_DIR`) for the app only.

| Script | Starts |
|---|---|
| `.\scripts\start-worker.ps1` | the worker |
| `.\scripts\start-api.ps1 [-ListenHost H] [-Port P]` | the API |
| `.\scripts\start-web.ps1 [-ListenHost H] [-Port P] [-NoWorker]` | the web UI, and a worker beside it |
| `sh scripts/start.sh worker\|api\|web [options]` | the same on Linux or macOS (`APP_ENV` picks the environment); `web` starts no worker |

The web UI only queues runs: a worker runs them. So `start-web.ps1` also starts a worker in the same console, and
Ctrl+C stops both. When the web UI stops some other way, the worker gets 10 seconds to stop by itself before it's
killed. Pass `-NoWorker` when a worker already runs elsewhere, for example as a scheduled task; more workers do no harm,
since they share the lock slots.

In VS Code, the **Web** launch configuration and the **Start web** task start the web UI alone. To get a worker too,
use the **Web + Worker** launch configuration (both under the debugger; stopping one stops both) or the
**Start web + worker** task (both side by side in the terminal). The debugger stays out of the runs' own processes
(`"subProcess": false`): started through debugpy, a run's process can't import the app and exits without running. To
debug a run's code, use the **Console command** configuration with `run TASK ... --now` or `run-repo REPO TASK ... --now`,
which runs it in that process.

`register-scheduled-task.ps1` registers a Task Scheduler job in the `\project-action-hub\` folder that runs as you while
you're logged on. Use it to start the worker at logon. To run a repository's task on a schedule, use ActionHub's own
[schedules](schedules.md) instead of a job per task, and never both for the same task: it would run twice. Add `-WhatIf` to see the job without registering it, and `-Force` to replace one.

```powershell
# the worker: starts at logon, restarted within a minute if it stops
.\scripts\register-scheduled-task.ps1 -Worker -Environment prod
# a repository's task on a schedule: run-repo <repo> <task> --now (Schedule: Once, Hourly, Daily, Weekly)
.\scripts\register-scheduled-task.ps1 -Repo Project-Rudra -Task my-task -Schedule Daily -At 06:30 -Environment prod
.\scripts\register-scheduled-task.ps1 -Repo 'Pdf Extractor' -Task my-task -Params 'folder=D:\My Files\', 'limit=5'
# one of the app's own tasks: run <task> --now
.\scripts\register-scheduled-task.ps1 -Task my-task -Schedule Weekly -DaysOfWeek Monday,Thursday -At 07:00 -Params name=value
```

`-Repo` and `-Task` take the names the `repos` command lists; the script doesn't check that they exist. Each `-Params`
item is one `key=value`, and spaces, quotes, JSON and trailing backslashes in it reach the task unchanged. Put items
in single quotes so PowerShell leaves them alone, and avoid `%NAME%` in them: Task Scheduler can replace it with that
environment variable's value.

The job's name defaults to `<repo>.<task>` for a repository's task, with `_` for characters Task Scheduler doesn't
allow, to the task's name for the app's own, or to `worker`; `-Name` changes it. To schedule one task twice, give each
job its own `-Name`. A task run is stopped after `-TimeLimitHours` (default 12). A last run result of `3` means a
worker runs it instead ([On a schedule](#on-a-schedule)).

To run a job whether or not anyone is logged on, open it in Task Scheduler and choose
**Run whether user is logged on or not**; Windows asks for the password there.
