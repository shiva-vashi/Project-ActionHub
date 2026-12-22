# ActionHub

[![Build and Test](https://github.com/shiva-vashi/Project-ActionHub/actions/workflows/build-and-test.yml/badge.svg)](https://github.com/shiva-vashi/Project-ActionHub/actions/workflows/build-and-test.yml)
[![CodeQL](https://github.com/shiva-vashi/Project-ActionHub/actions/workflows/codeql.yml/badge.svg)](https://github.com/shiva-vashi/Project-ActionHub/actions/workflows/codeql.yml)
![Python 3.14](https://img.shields.io/badge/python-3.14-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**One place to run every repository's command-line tasks.** ActionHub is a self-hosted task portal: each onboarded
repository publishes a `task-manifest.json` that lists its tasks and their inputs, and ActionHub turns those into
forms in a web UI, console commands and API calls. Every run goes through one queue with priorities, lock slots,
retries, timeouts, cancels and live progress, and its log is kept.

ActionHub knows nothing about an app's code. It runs the app's own command line, and the app reports progress by
writing events to a file. That agreement is the [task contract](docs/reference/task-contract.md).

## What it does

- **Reads onboarded repos** from [`contract/repos.json`](contract/repos.json) and checks each manifest against the
  contract schema; a repo whose manifest can't be used shows its problems instead of tasks.
- **Runs tasks without a shell** in the repo's folder, maps exit codes through the manifest, and kills the whole
  process tree on cancel or timeout.
- **Queues everything**: priorities, per-repo exclusive locks, retries and any number of workers sharing one queue.
- **Shows live progress**: done/total, items, log lines and the command's output, in the web UI, the console
  (`show RUN_ID`, `output RUN_ID`) and the API.
- **Sends an alert** to Discord or Slack when a run fails for good, if you turn it on.
- **Three ways in**: web UI, console and a JSON HTTP API (token-protected; FastAPI docs at `/docs`).

```mermaid
flowchart LR
    U[You] --> W[Web UI / console / API]
    W --> Q[(Run queue<br/>SQLite)]
    Q --> K[Worker]
    K -- "runs CLI" --> R[Onboarded repo]
    R -- "progress events" --> K
    M[contract/repos.json<br/>+ task-manifest.json] --> W
```

## Quick start

You need Python 3.14 and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
uv run python -m project_action_hub repos     # check the onboarded repos and their tasks
uv run python -m project_action_hub worker    # terminal 1: runs queued tasks until Ctrl+C
uv run python -m project_action_hub web       # terminal 2: the portal at http://127.0.0.1:8001
```

Run a repo task from the console:

```powershell
uv run python -m project_action_hub run-repo Project-Rudra <task> -p key=value --wait
```

Every command, the API and the scheduling scripts are in [Running the app](docs/operations/running.md).

## Onboarding a repository

1. In the repository, publish a `task-manifest.json` and write progress events as the
   [task contract](docs/reference/task-contract.md) describes.
2. Add the repository to [`contract/repos.json`](contract/repos.json) with its path, manifest and the commands that
   regenerate and test it.
3. Check it with `uv run python -m project_action_hub repos`.

[`contract/repos.json`](contract/repos.json) lists the repositories onboarded now; the `repos` command also shows their
tasks and any problem with their manifests.

## Documentation

| Page | Covers |
|---|---|
| [Running the app](docs/operations/running.md) | Console, worker, API, web UI and scripts |
| [Task contract](docs/reference/task-contract.md) | Manifest and progress event schemas, how repos are read and run |
| [Tasks](docs/operations/tasks.md) | Statuses, retries, timeouts, cancelling |
| [Schedules](docs/operations/schedules.md) | Running tasks hourly, daily or weekly |
| [Alerts](docs/operations/alerts.md) | Discord and Slack messages about failed runs |
| [Configuration](docs/reference/configuration.md) | Config layers, environments and every setting |
| [Logging](docs/operations/logging.md) | Log files and tracking IDs |
| [Development commands](docs/reference/development-commands.md) | Tests, lint, type checks: the same checks CI runs |
| [All docs](docs/INDEX.md) | Including the template guides |

## Project layout

```text
src/project_action_hub/   the app; imports point down: main → interfaces → tasks → bootstrap → ops → services → utilities → core
tests/                    unit/ mirrors the package; integration/ covers SQLite, locks, processes and HTTP
contract/                 the task contract: schemas, validate.py, repos.json
configs/                  JSON config: base, per environment, local overrides, per scope
scripts/                  project init, start and Windows Task Scheduler scripts
docs/                     operations, reference and template docs
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Pull requests run the checks in
[Development commands](docs/reference/development-commands.md).

## License

[MIT](LICENSE)
