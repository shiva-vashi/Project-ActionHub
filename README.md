# project-action-hub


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
