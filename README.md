# project-action-hub

ActionHub is a shared task portal. It reads the repositories onboarded in `contract/repos.json`, shows each one's
command-line tasks from its `task-manifest.json`, and runs them through one queue with limits, retries, cancels and
live progress. Every repository follows the same [task contract](docs/reference/task-contract.md).

## Quick start

You need Python 3.14 and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
uv run python -m project_action_hub repos
uv run python -m project_action_hub worker
uv run python -m project_action_hub web
```

`repos` checks what ActionHub reads, `worker` runs queued tasks until Ctrl+C, and `web` serves the portal at
<http://127.0.0.1:8001>: run the worker and the web UI in two terminals. The console's `run-repo` and the API queue
runs too; see [Running the app](docs/operations/running.md).

## Layout

| Folder | Holds |
|---|---|
| `src/project_action_hub/` | The application. Imports only point down: `main → interfaces → tasks → bootstrap → ops → services → utilities → core`. |
| `tests/` | `unit/` mirrors the package; `integration/` covers SQLite, locks, processes and HTTP; `helpers/` has fakes and builders. |
| `contract/` | The task contract every onboarded app follows ([Task contract](docs/reference/task-contract.md)). |
| `configs/` | JSON config: base, per environment, local overrides, per scope. |
| `scripts/` | `init_project.py` (rename a new project) and the start and scheduling scripts ([Running the app](docs/operations/running.md#scripts)). |
| `iac/` | Infrastructure as code (empty while the app deploys locally). |
| `docs/` | Operations, reference and template docs: start at [docs/INDEX.md](docs/INDEX.md). |

## Checks

The same checks run in CI on every pull request; [Development commands](docs/reference/development-commands.md)
lists them.

## License

[MIT](LICENSE)
