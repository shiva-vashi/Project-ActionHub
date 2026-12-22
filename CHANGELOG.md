# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Project created from the `shiva-vashi/python-repo-template` template.
- Task contract version 1 in `contract/`: the task manifest and progress event schemas, `validate.py`, and the
  onboarding list `repos.json` ([Task contract](docs/reference/task-contract.md)).
- ActionHub reads its onboarded repositories: `contract/repos.json` and each repository's `task-manifest.json`, checked
  with the contract's own `validate.py`. A repository whose manifest can't be used shows its problems instead of
  tasks ([Task contract](docs/reference/task-contract.md#how-actionhub-reads-the-repositories)).
- Console command `repos [--json]`: lists the onboarded repositories and their tasks, and exits 1 when a manifest
  can't be used ([Running the app](docs/operations/running.md#console)).
- Setting `hub.contract_dir`: the folder holding the task contract, default `contract`
  ([Configuration](docs/reference/configuration.md#hub)).
- Dependency `jsonschema`, which the contract's `validate.py` needs.
- ActionHub runs the onboarded repositories' tasks through their command line: the task `repo-task` builds the
  command with the contract's `build_argv`, runs it in the repository without a shell, with `ACTIONHUB_RUN_ID` and
  `ACTIONHUB_EVENTS_FILE` set, and maps its exit code through the manifest's `exit_codes`. A cancel or the timeout
  kills the command and every process it started, and an `exclusive` task takes the repository's run lock
  ([Task contract](docs/reference/task-contract.md#running-a-repository-task)).
- Each catalog load copies the usable manifests to `<metadata_dir>/manifests/`, and runs use that copy
  ([Task contract](docs/reference/task-contract.md#how-actionhub-reads-the-repositories)).
- A repository task run's progress events are checked and stored: done and total, items and log lines, in the new
  tables `repo_runs`, `repo_run_items` and `repo_run_logs` ([Tasks](docs/operations/tasks.md#tables)).
- Console command `run-repo REPO TASK [-p key=value ...] [--dry-run] [--now | --wait]`, and `show` prints a
  repository task run's progress ([Running the app](docs/operations/running.md#console)).
- A new web UI: a sidebar layout with a light and a dark theme, a card per onboarded repository with badges and a
  reload button, a page per repository with its tasks by category, a form per task made from its inputs schema, and
  live progress on a repository task's run page ([Running the app](docs/operations/running.md#web-ui)).
- API calls for the onboarded repositories: `GET /repos`, `GET /repos/{repo}`, `POST /repos/reload` and
  `POST /repos/{repo}/tasks/{task}`, and `GET /runs/{run_id}` returns a repository task run's `progress`
  ([Running the app](docs/operations/running.md#api)).
- Task option `internal`: a task queued only through its own call in `tasks.py`
  ([Adding a task](docs/template/adding-a-task.md)).
- `scripts/register-scheduled-task.ps1 -Repo <name> -Task <task>` schedules an onboarded repository's task
  ([Running the app](docs/operations/running.md#scripts)).
- A repository task run's page shows the command's output: the last 200 lines of its standard output and standard error,
  updated while it runs, each with its size and a link to the whole file as plain text. The console's
  `output RUN_ID [--stderr] [--tail N]` and the API's `GET /runs/{run_id}/output/{stdout|stderr}` give the same
  ([Running the app](docs/operations/running.md#web-ui)).
- Whether a worker is running: every page's sidebar shows how many are, and without one the **Runs** page and a queued
  run's page say so, with the command that starts one. `queue` prints it too (its `--json` output is unchanged), and the
  API's `GET /health` returns the count as `workers` ([Running the app](docs/operations/running.md#worker)).
- **Run again** on a repository task run's page: opens the task's form filled in with that run's inputs and dry-run
  setting, to check and queue. It names every input it couldn't fill in
  ([Running the app](docs/operations/running.md#running-a-task-again)).
- The web UI shows how tasks last went: the last run on each repository's and task's card, and a task's last 5 runs under
  its form. Two new indexes on `task_runs` find them, added when the app next starts
  ([Running the app](docs/operations/running.md#finding-runs)).
- The **Runs** page filters by repository and status (`/runs?repo=&status=`) and keeps the filter when it refreshes
  ([Running the app](docs/operations/running.md#finding-runs)).
- A repository task's form takes an optional priority ([Running the app](docs/operations/running.md#web-ui)).
- The worker's housekeeping deletes a run's output folder, `<output_dir>/<run_id>/`, once the run is gone from the
  database and nothing in the folder changed for `tasks.history_keep_days`. Before, these folders were kept forever.
  Nothing else in `output_dir` is touched ([Tasks](docs/operations/tasks.md#housekeeping)).
- A repository task can declare its own `timeout_seconds` and, with `retry`, that it's safe to run again after a
  failure, in its manifest. Both are optional, so the contract stays version 1. The task's page, `repos --json` and the
  API's `/repos` show them ([Task contract](docs/reference/task-contract.md#timeout-and-retry)).
- Alerts: a message to Discord or Slack when a run ends for good as failed, abandoned runs included, off by default. The
  new `alerts` settings turn them on, and a webhook URL may only be in `secrets.json` or an `APP__` variable. The end of a
  run queues its alert in the new table `run_alerts`, and a worker sends it, with a few retries; one over a day old is
  dropped. The run's error text is included only with `alerts.error_excerpt`, and `alerts test` sends a test message
  ([Alerts](docs/operations/alerts.md)).
- Schedules: a worker queues runs of a repository's task by itself, hourly, daily or weekly, in the computer's local time.
  Create, change, pause, resume and delete them in the web UI (**Schedules**, and **Schedule this task** on a task's
  page), with the console's `schedules` commands or the API's `/schedules`. A time is skipped while the schedule's last
  run hasn't finished, and one missed by more than an hour isn't made up for. They're kept in the new table `schedules`,
  added when the app next starts; restart the worker too, since an older one queues no schedules
  ([Schedules](docs/operations/schedules.md)).
- Workflow `windows-tests.yml` runs the tests on Windows for every pull request and push to `main` and `stage`
  ([Development commands](docs/reference/development-commands.md#ci)).

### Changed

- `tasks.py` is now the package `tasks/`, with a module per job. It exports the same names, so nothing changes for the
  interfaces ([Layers](docs/template/layers.md#the-tasks-package)).
- The web UI's `app.py` is split into a module of routes each for repositories, schedules and runs, with the pages and
  the schedule form in their own, and `services/repos.py` is now the package `services/repos/`. Nothing changes for
  users ([Layers](docs/template/layers.md#the-web-and-repos-packages)).
- The worker's `dispatcher.py` is split: launching a run's process, cleaning up after dead runs and housekeeping have
  modules of their own, and the classes that keep rows in the database share one base, `SqliteStore`. Nothing changes for
  users ([Layers](docs/template/layers.md#the-worker-and-the-stores)).
- The code follows the layer rules and SOLID more closely. The console's `cli.py`, the API's `app.py` and the web UI's
  `app.js` are split by job; the `App` no longer offers the engine to interfaces, and only `tasks/` can queue an internal
  task; a failed database call is a `StorageError` instead of an error of `sqlite3`, which is also the type the log shows
  ([Layers](docs/template/layers.md)).
- A run's ID and a backup's file name take their time from the app's clock.
- On Linux and macOS, a run stopped at its timeout or after its cancel grace period is killed at once (SIGKILL), as on
  Windows; its exit code is then -9, not -15.
- Pressing Ctrl+C while the API or web server starts or stops prints `Aborted` instead of a traceback.
- The layer test also fails when an interface imports `bootstrap`, `ops`, `services`, `utilities` or a module of `tasks/`
  ([Layers](docs/template/layers.md#how-its-enforced)).
- The docs name ActionHub's own schedules as the usual way to run a task on a schedule.
  `scripts/register-scheduled-task.ps1` works as before: use it to start the worker at logon, and don't schedule the same
  job in both ([Running the app](docs/operations/running.md#on-a-schedule)).
- ECS log events follow Metrics-Nest's shared event schema: `service.name` is the repo name `Project-ActionHub`
  (setting `logging.service_name`), `service.environment` is no longer written, scope / task / step go in
  `app.channel` / `app.playlist` / `app.topic` (were `app.scope` / `app.task` / `app.step`), `app.schema` is `1`, and
  `CRITICAL` is written as `log.level` `error` ([Logging](docs/operations/logging.md#ids-on-every-event)).
- A task run's own log files are `<logs_dir>/<run_id>.log` and `<logs_dir>/<run_id>-events.jsonl` (were
  `<logs_dir>/runs/<run_id>.log` and `.jsonl`), so Metrics-Nest's Filebeat reads them. Files left in the old `runs/`
  folder are no longer pruned and can be deleted ([Logging](docs/operations/logging.md#per-run-log-files)).

- `scripts/start-web.ps1` also starts a worker in the same console, so runs queued from the web UI get run; Ctrl+C
  stops both, and `-NoWorker` starts the web UI alone ([Running the app](docs/operations/running.md#scripts)).
- VS Code: the **Web + Worker** launch configuration and the **Start web + worker** task start the web UI and a worker
  together ([Running the app](docs/operations/running.md#scripts)).
- The **Runs** page shows its form for queueing a task only when there are tasks to queue by name, which ActionHub itself
  has none of, and stops refreshing while that form is being filled in
  ([Running the app](docs/operations/running.md#web-ui)).
- The README points to `contract/repos.json` and the `repos` command instead of listing the onboarded repositories.
- README rewritten: what ActionHub does, a flow diagram, quick start, onboarding steps, a docs table and badges; the
  package description in `pyproject.toml` now describes ActionHub instead of the template.
- The web UI's runs page moved from `/` to `/runs`; `/` now lists the onboarded repositories
  ([Running the app](docs/operations/running.md#web-ui)).
- `repo-task` is internal: `tasks`, the API's `GET /tasks` and the web UI's run form no longer list it, and
  `POST /runs` and `run repo-task` refuse it with `422`, so a repository task is always checked against its manifest
  before it's queued ([Tasks](docs/operations/tasks.md#repository-tasks)).
- The console and the web UI read repositories and progress through `tasks.py` only, as
  [Adding an interface](docs/template/adding-an-interface.md) requires.
- When the worker stops a run by force (its timeout, or a cancel past `tasks.cancel_grace_seconds`), it now also kills
  the programs the run's process started: the run's process keeps their process IDs in
  `<metadata_dir>/locks/runs/<run_id>.pids`, and the worker kills each one's process tree. Before, a repository's
  command kept running ([Tasks](docs/operations/tasks.md#stopping-a-run-by-force)).
- The catalog refuses `repos.json` when a repository's `name` contains `/` or is `.` or `..`: the web UI's and the
  API's `/repos/<name>` can't address such a name
  ([Task contract](docs/reference/task-contract.md#how-actionhub-reads-the-repositories)).
- `show` quotes a repository task's command line with Windows rules on Windows, POSIX rules elsewhere
  ([Running the app](docs/operations/running.md#console)).
- Docs: the `repo_*` error codes ([Logging](docs/operations/logging.md#error-codes)), where repository runs keep
  their files ([Configuration](docs/reference/configuration.md#paths)), and the full run sequence in
  [Task contract](docs/reference/task-contract.md#how-a-run-works).

- `tasks.max_concurrent` is `2` (was `1`), so two repositories' tasks can run at once
  ([Configuration](docs/reference/configuration.md#tasks)).

- The error of a failed repository task run quotes the end of standard error from the start of a line when it can,
  instead of from the middle of one, and no longer reads the whole file for it
  ([Task contract](docs/reference/task-contract.md#running-a-repository-task)).
- The run page's progress log keeps its scroll position when the page updates
  ([Running the app](docs/operations/running.md#web-ui)).

- A repository task that timed out is no longer run again automatically, unless its manifest declares `retry.safe`.
  Before, it was retried up to `tasks.max_attempts` times, so a task that uploads could have uploaded again. A run that
  an older version put back in the queue after a timeout fails instead of starting again. A task declared safe is also
  retried after `failed` and `crashed`; `busy` is retried as before
  ([Task contract](docs/reference/task-contract.md#timeout-and-retry)).
- The web UI answers a config error, such as an invalid scope name in the **Runs** page's form, with `422` instead of
  `400`, as the API does ([Running the app](docs/operations/running.md#web-ui)).
- A repository task's timeout counts from its command's start, not from before the wait for the repository's run lock,
  and the error of a run it stopped says which limit applied
  ([Task contract](docs/reference/task-contract.md#running-a-repository-task)).
- The layer check also fails when an interface uses the task engine directly instead of through `tasks.py`
  ([Layers](docs/template/layers.md#interfaces-and-the-task-engine)).
- A task's context no longer holds the whole run store: `ctx.store` is gone. Tasks have `ctx.is_cancel_requested()` and
  `ctx.clock` instead ([Adding a task](docs/template/adding-a-task.md)).

### Removed

- `Services` and `build_services` in `bootstrap.py` and `LocalFiles` in `services/files.py`, which nothing used since
  the example task went. The `paths.input_dir` setting stays.
- The template's `word-count` example task, with its `ops/reports/` feature and `utilities/text.py`: ActionHub's
  only task is now `repo-task`, so the task lists show only the onboarded repositories' tasks
  ([Tasks](docs/operations/tasks.md)). Tests queue a test-only `greet` task instead.

### Fixed

- A repository task's input called `dry_run` no longer clashes with the web form's **Dry run** box. Before, ticking that
  input queued a dry run and dropped the input. The form now posts inputs as `input.<name>`
  ([Running the app](docs/operations/running.md#web-ui)).
- Runs started by the VS Code **Worker** launch configuration failed as abandoned ("exited with code 0 without
  recording a result"): the debugger started each run's process through debugpy, where it couldn't import the app.
  The configuration no longer debugs the runs' processes ([Running the app](docs/operations/running.md#scripts)).

- A click anywhere on a repository's or a task's card in the web UI opens it; before, only the card's title was a
  link, so clicking the rest of a task card never reached its form ([Running the app](docs/operations/running.md#web-ui)).
- A repository task run's progress log keeps the events file's order: a warning about a skipped events line now sits
  where that line was, not after the rest of its batch
  ([Task contract](docs/reference/task-contract.md#running-a-repository-task)).
- A database or file failure while recording a repository task's progress, such as `database is locked`, no longer
  kills the task's command or fails a run whose command succeeded: it's logged as a warning, and the events are kept
  and recorded at the next poll ([Task contract](docs/reference/task-contract.md#running-a-repository-task)).
- A repository's command no longer gets ActionHub's own virtual environment (`VIRTUAL_ENV` and its scripts folder on
  `PATH`), so a manifest that runs plain `python` gets the machine's Python
  ([Task contract](docs/reference/task-contract.md#the-commands-environment)).
- Non-ASCII output of a repository's Python command is readable on Windows: `PYTHONIOENCODING` is set to `utf-8` for
  the command, unless it's already set ([Task contract](docs/reference/task-contract.md#the-commands-environment)).
- `scripts/register-scheduled-task.ps1` quotes `-Params` values that hold backslashes before a quote or at the end, such
  as `folder=D:\My Files\`, so they reach the task unchanged ([Running the app](docs/operations/running.md#scripts)).
- One repository's long run no longer holds up the others: a queued run of an `exclusive` task isn't claimed, and takes
  no lock slot, while another `exclusive` task of the same repository runs, and the runs behind it pass it. Before, it
  took a slot and waited there. Runs have a new `lock_key` (migration `0002_task_runs_lock_key.sql`, applied at
  startup), and `run-repo ... --now` for a busy repository exits `3` with the run left queued. Restart running
  workers after the upgrade ([Tasks](docs/operations/tasks.md#order-and-slots)).
- A run that died with its worker no longer shows as running until another worker starts: the web UI, the API and the
  console record it as failed, error code `abandoned`, when they read runs. The run's page reaches that state by itself,
  `--wait` ends, and the step and items it was in show as *not finished*
  ([Tasks](docs/operations/tasks.md#abandoned-runs-and-orphans)).
- A repository's command no longer keeps running after its worker and its run's process both died: it's killed before the
  run is recorded as abandoned, so the repository's next `exclusive` task doesn't start beside it. The same goes when
  only the run's process died. The pids file now also holds each program's creation time, so a process that got a
  reused process ID is never killed. Restart running workers and the web UI after the upgrade
  ([Tasks](docs/operations/tasks.md#abandoned-runs-and-orphans)).
- A run with a scope that runs in the caller's process keeps the `overrides` and `environ` given to `tasks.open_app()`.
  Before, its scope's config was loaded without them, from the files and this process's own environment variables
  ([Tasks](docs/operations/tasks.md#one-process-per-run)).
- An unexpected error while starting a run's process no longer stops the worker and leaves the run `running`: the run
  fails with error code `unknown`, its slots are freed and the worker carries on
  ([Tasks](docs/operations/tasks.md#one-process-per-run)).
- An alert service without a message format of its own is refused, instead of being sent Slack's format.
- `Recent` on the **Runs** page lists the latest 25 finished runs, also when more runs than that are queued
  ([Running the app](docs/operations/running.md#finding-runs)).
- The worker's housekeeping also removes the lock files of workers that are gone, once they are a day old
  ([Tasks](docs/operations/tasks.md#housekeeping)).
