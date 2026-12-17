---
title: Running the app
last_updated: 2026-12-17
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
| `run TASK ... --now` | queue it and run it in this process now, taking the lock slots here; if they're busy the run stays queued for a worker |
| `run TASK ... --wait [--timeout S]` | queue it and wait for a worker to finish it |
| `run-repo REPO TASK [-p key=value ...] [--params JSON] [--priority N] [--dry-run] [--now \| --wait [--timeout S]]` | queue a run of an onboarded repository's task (see [Task contract](../reference/task-contract.md#running-a-repository-task)); `--now` and `--wait` work as for `run`, and also print how far it got |
| `runs [--status S] [--task T] [--limit N] [--json]` | recent runs, newest first |
| `queue [--json]` | running runs, then queued runs in start order |
| `show RUN_ID [--json]` | one run, its inputs, result and steps; for a repository task, also its command line, progress, items and latest 20 log lines (`--json`: every line, under `progress`) |
| `cancel RUN_ID` | cancel a queued run; ask a running one to stop at its next step |
| `priority RUN_ID N` | change a queued run's priority |
| `config show [--scope S]` | every setting, its value (secrets masked) and the file or variable that set it |
| `db backup TARGET` | copy the database (a file, or into an existing folder) while the app runs |

`--tracking-id ID` logs the command under your own tracking ID, to follow one request across systems.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | done; with `--now` / `--wait`, the run succeeded |
| `1` | the run failed, or the command was refused (one `Error:` line on stderr) |
| `2` | bad options or arguments |
| `3` | busy: the slots were taken (`--now`) or the run hadn't finished (`--wait --timeout`) |
| `4` | the run was cancelled |

## Worker

`project-action-hub worker` starts each ready run in its own process (`python -m project_action_hub run-claimed <run_id>`, with
the worker's config folder and environment), within the lock slots. Run as many workers as you like against the same
`metadata_dir`: the slots are shared. Ctrl+C (or SIGTERM) stops starting runs; runs already going keep running and
record their own result. See [Tasks](tasks.md) for statuses, retries, timeouts and cancelling.

### On a schedule

Queue the run from the scheduler and let the worker run it, or run it in place:

    project-action-hub --env prod run word-count --now

With `--now` the exit code is the run's, so the scheduler sees failures. On Windows,
`scripts/register-scheduled-task.ps1` sets up the Task Scheduler job ([Scripts](#scripts)).

## API

JSON over HTTP; FastAPI's docs are at `/docs`.

| Call | Does |
|---|---|
| `GET /health` | status, version, environment (no token needed) |
| `GET /tasks` | the tasks and the JSON schema of their inputs |
| `POST /runs` | queue a run: `{"task", "params", "scope", "priority", "dry_run"}` → `201` and the run |
| `GET /runs?status=&task=&limit=` | recent runs |
| `GET /runs/queue` | running, then queued runs |
| `GET /runs/{run_id}` | the run and its steps |
| `POST /runs/{run_id}/cancel` | cancel it |
| `PATCH /runs/{run_id}` | `{"priority": N}` |

- **Tracking:** send `X-Tracking-ID` (or `X-Request-ID`) and the request, its run and the run's steps log under it;
  the response returns it in `X-Tracking-ID`. Each request logs one `http.request` event with status and duration.
- **Errors:** `{"error", "detail", "tracking_id"}` with `404` unknown task or run, `409` the run's state forbids it,
  `422` bad input.
- **Access:** only `Host` headers in `server.allowed_hosts` are served. With `APP__SERVER__API_TOKEN` set, every call
  but `/health` needs `Authorization: Bearer <token>`. The API refuses to listen beyond this machine without a token.

## Web UI

`/` shows running, queued and recent runs (it refreshes every 10 s) and a form to queue a run; `/runs/<run_id>`
shows one run with its steps, a cancel button and a priority form. Forms are accepted only from the UI's own origin
(`Origin` or `Referer` in `server.allowed_hosts`). The UI has no sign-in, so it only listens on this machine; to
reach it from elsewhere, put it behind a reverse proxy that authenticates.

## Scripts

`scripts/` starts the app from the repository root with `uv run --no-sync python -m project_action_hub`, whichever folder
you call them from. Each takes `-Environment dev|stage|prod` (default `dev`) and `-ConfigDir`, and sets `APP_ENV`
(and `APP_CONFIG_DIR`) for the app only.

| Script | Starts |
|---|---|
| `.\scripts\start-worker.ps1` | the worker |
| `.\scripts\start-api.ps1 [-ListenHost H] [-Port P]` | the API |
| `.\scripts\start-web.ps1 [-ListenHost H] [-Port P]` | the web UI |
| `sh scripts/start.sh worker\|api\|web [options]` | the same on Linux or macOS (`APP_ENV` picks the environment) |

`register-scheduled-task.ps1` registers a Task Scheduler job in the `\project-action-hub\` folder that runs as you while
you're logged on. Add `-WhatIf` to see the job without registering it, and `-Force` to replace one.

```powershell
# a task on a schedule: run <task> --now (Schedule: Once, Hourly, Daily, Weekly)
.\scripts\register-scheduled-task.ps1 -Task word-count -Schedule Daily -At 06:30 -Environment prod
.\scripts\register-scheduled-task.ps1 -Task word-count -Schedule Weekly -DaysOfWeek Monday,Thursday -At 07:00 -Params pattern=*.txt
# the worker: starts at logon, restarted within a minute if it stops
.\scripts\register-scheduled-task.ps1 -Worker -Environment prod
```

The job's name defaults to the task's (or `worker`; `-Name` changes it). A task run is stopped after
`-TimeLimitHours` (default 12). To run a job whether or not anyone is logged on, open it in Task Scheduler and choose
**Run whether user is logged on or not**; Windows asks for the password there.
