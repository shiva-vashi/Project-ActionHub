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
| 2 | `interfaces/` | `console/`, `api/`, `web/` and what they share (`http.py`, `server_cli.py`): parse, call `tasks`, show. Each may hold its own helpers, such as `web/forms.py` | `tasks` and below |
| 3 | `tasks/` | the task registry, the task declarations and the calls interfaces make (`open_app`, `run_here`, …) | `bootstrap` and below |
| 4 | `bootstrap.py` | builds services from config (the composition root) | `ops` and below |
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
| `app.py` | `App`, `read_config` and `open_app` |
| `repo_tasks.py` | runs of the onboarded repositories' tasks: queueing, progress, latest runs, output |
| `scheduling.py` | schedules, and what the worker queues their runs with |
| `runs.py` | workers, running and waiting for a run, dead runs |
| `maintenance.py` | the database backup and the test alerts |

A test that replaces a name patches the module that looks it up, not the package: `tasks.maintenance` for
`build_webhook_sender`, for example. For the registry, call `use_registry` in `tests/helpers/app.py`.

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

A class that keeps rows in the app's database extends `SqliteStore` (`core/db/store.py`), which opens its connections
and gives the time as it's stored: `RunStore`, `AlertOutbox`, `RepoRunStore` and `ScheduleStore`.

## Independence

`interfaces.console`, `interfaces.api` and `interfaces.web` never import each other, so any one can be removed or
replaced alone. Code two of them share lives directly under `interfaces/`.

## Interfaces and the task engine

Interfaces leave the task engine (`core/tasking/`) to `tasks`: they use its calls and `App.queue`, never
`App.engine`. From `core.tasking` they may import only what describes a run: `RunRecord`, `RunStatus`, `StepRecord`,
`StepStatus` and the `EXIT_*` codes.

## How it's enforced

`tests/unit/test_layers.py` runs with the other tests (and so in CI). It parses every module under
`src/project_action_hub/` with the standard library's `ast` and fails, naming the file and line, when:

- an import points up a layer, or between two independent interfaces;
- a top-level module or package belongs to no layer (add it to `LAYERS`);
- an import is relative;
- a module under `interfaces/` reads an attribute called `engine`, or imports anything else from `core.tasking`.

The rules are data in `tests/helpers/layers.py`: `LAYERS` (highest first), `INDEPENDENT` and `ENGINE_TYPES`. A new
top-level layer or a new interface is added there. Run the test alone with
`uv run python -m pytest tests/unit/test_layers.py`.
