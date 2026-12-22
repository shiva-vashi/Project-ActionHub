---
title: Layers
last_updated: 2026-12-22
---

# Layers

[Docs](../INDEX.md) › Template › Layers

The package `src/project_action_hub/` is split into layers. A module may import its own layer or any layer **below** it,
never one above.

| # | Layer | Holds | May import |
|---|---|---|---|
| 1 | `__main__.py`, `main.py` | the entry point: picks the interface from the first argument | everything below |
| 2 | `interfaces/` | `console/`, `api/`, `web/` and what they share (`http.py`, `listening.py`, `command_line.py`, `server_cli.py`): parse, call `tasks`, show. Each may hold its own helpers, such as `web/forms.py` | `tasks` (the package, not its modules) and `core` |
| 3 | `tasks/` | the task registry, the task declarations and the calls interfaces make (`open_app`, `run_here`, …) | `bootstrap` and below |
| 4 | `bootstrap.py` | builds the services and the features' stores from config (the composition root); `open_engine` builds the engine | `ops` and below |
| 5 | `ops/<feature>/` | the work: tracked steps, input models, protocols for what it needs, feature migrations (`ops/repo_tasks/` and `ops/schedules/`, each with its `migrations/`) | `services` and below |
| 6 | `services/` | talks to the outside world: files, HTTP, databases, programs (`commands.py` runs a command line and kills its process tree; `repos/` reads the onboarded repositories) | `utilities`, `core` |
| 7 | `utilities/` | small pure helpers with no state or I/O | `core` |
| 8 | `core/` | config, logging, the database, the task engine, the clock, exceptions | `core` only |

`resources/` holds data files the package reads (`importlib.resources`); it has no code. The package root
(`project_action_hub/__init__.py`) may be imported by anything and imports nothing from the project.

## The `tasks` package

Interfaces import the package and call the names it exports (`tasks.open_app(...)`). Behind it is a module per job:

| Module | Holds |
|---|---|
| `declarations.py` | `REGISTRY`, the task declarations and `MIGRATIONS` |
| `app.py` | `App`, `read_config` and `open_app`; `Internals`, the engine and stores the other modules here get with `internals(app)` |
| `repo_tasks.py` | runs of the onboarded repositories' tasks: queueing, progress, latest runs, output |
| `scheduling.py` | schedules, and what the worker queues their runs with |
| `runs.py` | workers, running and waiting for a run, dead runs |
| `maintenance.py` | the database backup and the test alerts |

A test that replaces a name patches the module that looks it up, not the package: `tasks.maintenance` for
`build_webhook_sender`, for example. For the registry, call `use_registry` in `tests/helpers/app.py`.

## The `console` and `api` packages

`interfaces/console/` has a module of commands per area:

| Module | Holds |
|---|---|
| `cli.py` | `main`, the options before the command, and the list of commands, in the order `--help` shows them |
| `queue_commands.py`, `read_commands.py`, `schedule_commands.py`, `admin_commands.py` | the commands, as plain functions |
| `options.py`, `params.py`, `printing.py` | opening the app, reading `--param`, printing |

`interfaces/api/` has `app.py` (`create_app`: sign-in, errors, `/health`), a module of routes per area
(`run_routes.py`, `repo_routes.py`, `schedule_routes.py`) and `bodies.py`, the JSON it takes and gives.

## The `web` and `repos` packages

`interfaces/web/` has a module of routes per area, and what they share:

| Module | Holds |
|---|---|
| `app.py` | `create_app`: the middleware, static files, templates, same-origin check and error page |
| `repo_routes.py`, `schedule_routes.py`, `run_routes.py` | the routes for repositories, schedules and runs, each added by its `add_..._routes(web, pages, same_origin)` |
| `pages.py` | `Pages`, which renders every full page |
| `forms.py` | a task's form fields from its inputs schema, and posted values read back |
| `schedule_form.py` | a schedule's form, posted or filled in from a stored schedule |
| `run_info.py` | how a run is named and dated, and the redirect to its page |
| `static/*.js` | a script per job: `theme.js`, `reload.js`, `schedule_form.js`, `run_page.js` |

`services/repos/` exports its names from the package, as `tasks` does:

| Module | Holds |
|---|---|
| `contract.py` | `ContractValidator` and `load_validator`: the contract's `validate.py` |
| `models.py` | `Repo`, `RepoTask` and `RetryRule` |
| `snapshots.py` | the copies of the manifests that runs read |
| `catalog.py` | `RepoCatalog`, which loads and checks the repositories |

## The worker and the stores

In `core/tasking/`, the worker is a module per job:

| Module | Holds |
|---|---|
| `dispatcher.py` | `Dispatcher`: the loop that starts runs, watches them, and stops them at a timeout or a cancel |
| `launcher.py` | `Launcher`, and `SubprocessLauncher`, which starts a run's process |
| `orphans.py` | cleaning up after a dead run: killing the programs it left, recording it as abandoned |
| `housekeeping.py` | the hourly clean-up of old runs, output folders, logs, lock files and pids files |
| `attempts.py` | whether a failed attempt is retried or ends the run, for the dispatcher and the run's own process |

Runs are queued through one of two classes. `TaskQueue` is what interfaces get: it refuses internal tasks.
`RunSubmitter` queues any task and takes a lock key, a number of attempts and other changes to store with the run; only
`tasks/` uses it.

A class that keeps rows in the app's database extends `SqliteStore` (`core/db/store.py`), which opens its connections
and gives the time as it's stored: `RunStore`, `AlertOutbox`, `RepoRunStore` and `ScheduleStore`.

- A failed database call reaches callers as `StorageError`, or `StorageUnavailableError` when trying again may work, never
  as an error of `sqlite3`.
- Two stores change their tables together by passing an `OpenTransaction` on (`AlongWith`, `OnFinish` in `store.py`).
- A feature's store reads runs with the functions of `core/tasking/rows.py`, so only the core knows the columns of
  `task_runs`.

## Independence

`interfaces.console`, `interfaces.api` and `interfaces.web` never import each other, so any one can be removed or
replaced alone. Code two of them share lives directly under `interfaces/`.

## Interfaces and the task engine

Interfaces leave the task engine (`core/tasking/`) to `tasks`: they use its calls, `App.queue` and `App.repos`. The
`App` doesn't offer the engine. From `core.tasking` they may import only what describes a run: `RunRecord`,
`RunStatus`, `StepRecord`, `StepStatus` and the `EXIT_*` codes.

## How it's enforced

`tests/unit/test_layers.py` runs with the other tests (and so in CI). It parses every module under
`src/project_action_hub/` with the standard library's `ast` and fails, naming the file and line, when:

- an import points up a layer, or between two independent interfaces;
- a top-level module or package belongs to no layer (add it to `LAYERS`);
- an import is relative;
- a module under `interfaces/` imports `bootstrap`, `ops`, `services`, `utilities`, or a module of `tasks/`;
- a module under `interfaces/` reads an attribute called `engine` or `_internals`, or imports anything else from
  `core.tasking`.

The rules are data in `tests/helpers/layers.py`: `LAYERS` (highest first), `INDEPENDENT`,
`INTERFACE_IMPORTS`, `HIDDEN_ATTRIBUTES` and `ENGINE_TYPES`. A new
top-level layer or a new interface is added there. Run the test alone with
`uv run python -m pytest tests/unit/test_layers.py`.
