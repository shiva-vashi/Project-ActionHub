---
title: Adding an interface
last_updated: 2026-12-22
---

# Adding an interface

[Docs](../INDEX.md) › Template › Adding an interface

An interface is a way into the app: the console, the API and the web UI are the three the template has. Every one
does the same thing: parse the request, call `tasks`, show the result.

## Rules

- **Call only `tasks`**, through the names the package exports, not its modules. Open the app with
  `tasks.open_app(...)` and use:
  - `App.queue` for runs: submit, history, get, steps, cancel, set priority;
  - `App.repos` for the onboarded repositories: `repos()`, `get(name)`, `reload()`;
  - `tasks.queue_repo_task` to queue a repository's task and `tasks.repo_progress` to read how far its run got;
  - `tasks.record_dead_runs` before every read of runs, so a run that died with its worker doesn't show as running;
  - `tasks.worker_count` and `tasks.worker_command` to say whether a worker is running and how to start one;
  - `tasks.run_here`, `tasks.wait_for`, `tasks.run_worker` and `tasks.backup_database`.

  Types `tasks` exports (`tasks.Repo`, `tasks.RepoTask`, `tasks.RepoRunProgress`) and types and errors from
  `core` (`RunRecord`, `AppError`, `LogContext`) are fine; `ops`, `services` and the engine are not, and
  `tests/unit/test_layers.py` fails when an interface imports them. A new capability goes into the
  module of `tasks/` it fits ([Layers](layers.md#the-tasks-package)) and into the package's `__all__` first, so every
  interface can use it.
- **Stay independent.** `interfaces.console`, `interfaces.api` and `interfaces.web` never import each other. What
  two of them share goes in a module directly under `interfaces/`, as `http.py` and `listening.py` do.
- **Hold no task logic.** Tasks reach every interface through the registry: adding a task changes no interface.
  Code that only shapes one interface's input or output stays in that interface, as `interfaces/web/forms.py` turns
  a repository task's inputs schema into form fields and the posted form back into inputs.

## A console command

Add a function to the module in `interfaces/console/` it fits, such as `read_commands.py`, and name it in `cli.py` with
`cli.command("<name>")(read_commands.<function>)` (or on a sub-app such as `db_cli`).
Take the shared options with `opts = options_of(ctx)`, open the app with `opts.open()`, pass `opts.log()` as the
`ctx` of every call so it logs under the command's tracking ID, and return an `EXIT_*` code when the command has a
result to report. Errors that subclass `AppError` print one `Error:` line and exit `1` on their own.

## A new server

1. Make a package `interfaces/<name>/` with a `create_app(app: tasks.App) -> FastAPI` and, in `__init__.py`, a
   `build(app)` that returns `(asgi_app, host, port)` and a `main(argv)` that calls
   `server_main("<name>", build, argv)`. `interfaces/web/__init__.py` is the shortest example.
2. In `create_app`, call `add_common_middleware(api, server, operation="<name>.request")` from `interfaces/http.py`.
   That gives the `Host` allow-list and **request tracking**: each request gets a `LogContext` from its
   `X-Tracking-ID` / `X-Request-ID` header (or a new ID), the response returns it in `X-Tracking-ID`, and one
   `http.request` event logs method, path, status and duration. In a handler, `request_log(request)` returns that
   context: pass it as `ctx=` to the `tasks` calls.
   When there are many routes, put each area's in its own module with an `add_..._routes(...)` function that
   `create_app` calls, as `interfaces/api/` does ([Layers](layers.md#the-console-and-api-packages)).
3. Use `check_bind(...)` from `interfaces/listening.py` in `build` if it must only listen on this machine.
4. Register it in `main.SERVERS` (`{"api": api.main, "web": web.main, "<name>": <name>.main}`), add its port to the
   `server` settings if it needs one, and add `"interfaces.<name>"` to `INDEPENDENT` in `tests/helpers/layers.py`.
5. Test it with FastAPI's `TestClient` on `helpers.app.make_app(tmp_path)`, as `tests/unit/interfaces/test_api.py`
   does.

See [Layers](layers.md) for the import rules and [Running the app](../operations/running.md) for the existing
interfaces.
