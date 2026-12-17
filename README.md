# app_template

A GitHub template for Python applications: layered JSON config, a logging context that carries one tracking ID end
to end, and a task runner with a priority queue, file locks and run history in SQLite. Every way into the app
(console, API, web) goes through the same tasks.

> **Status:** complete: skeleton, tooling, config, logging, task engine, interfaces, docs, the setup script, the
> template sync and the operations scripts are in place; see [CHANGELOG.md](CHANGELOG.md).

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and Python 3.14 (`uv python install 3.14`). In a new repository made from
the template, first rename the app ([Creating a project](docs/template/creating-a-project.md)):

```powershell
uv run --no-project python scripts/init_project.py --name order-sync --owner @shiva-vashi/orders
```

Then:

```powershell
uv sync
uv run python -m pytest
uv run python -m app_template tasks
uv run python -m app_template run word-count --now
```

The last command counts the words in `var/input/*.txt` and writes `var/output/<run_id>/word_counts.json`.
[Running the app](docs/operations/running.md) covers the console, the worker, the API and the web UI.

## New project, end to end

From the template to a first green pull request, using project `order-sync` (package `order_sync`) as the
example. [Creating a project](docs/template/creating-a-project.md) has the details of each step.

```mermaid
flowchart TD
    subgraph GH1[GitHub]
        A["1. Create repo from template"]
    end
    subgraph LOCAL[Local machine]
        B["2. Clone"] --> C["3-4. Rename with init_project.py"]
        C --> D["5. Configure local + secrets"]
        D --> E["6-7. Checks and smoke test"]
        E --> F["8. Commit and push main"]
        F --> G["9. Create stage"]
    end
    subgraph GH2[GitHub settings]
        H["10. Rulesets"] --> I["11. Dependabot, auto-merge"]
        I --> J["12. TEMPLATE_SYNC_TOKEN"]
    end
    subgraph FLOW[Everyday flow]
        K["13. Feature branch → PR into stage"] --> L["14. PR stage → main, Create Release"]
    end
    A --> B
    G --> H
    J --> K
```

| # | Step | Where | Command or action | Result |
|---|---|---|---|---|
| 1 | Create the repository | GitHub | `gh repo create shiva-vashi/order-sync --private --template shiva-vashi/python-repo-template --clone`, or **Use this template › Create a new repository** | A new repository with one commit, no template history |
| 2 | Clone and enter it | Local | `cd order-sync` (skip the clone if `--clone` was used) | A working copy on `main` |
| 3 | Preview the rename | Local | `uv run --no-project python scripts/init_project.py --name order-sync --owner @shiva-vashi/orders --dry-run` | The list of files it would change; nothing written |
| 4 | Rename the app | Local | Same command without `--dry-run` | `src/order_sync/`, new names in every file, `.github/template.json`, empty `CHANGELOG.md`, `uv.lock` and `.venv` refreshed |
| 5 | Configure this machine | Local | `Copy-Item configs\config.local.example.json configs\config.local.json` and `Copy-Item configs\secrets.template.json configs\secrets.json`, then fill them in | Local settings and secrets, both gitignored ([Configuration](docs/reference/configuration.md#secrets)) |
| 6 | Install hooks and run the checks | Local | `uv run python -m pre_commit install`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run python -m mypy`, `uv run python -m pytest --cov` | All pass: the same checks CI runs |
| 7 | Smoke test | Local | `uv run python -m order_sync run word-count --now` | `var/output/<run_id>/word_counts.json` |
| 8 | Commit and push `main` | Local | Update the README description and status, then `git add -A`, `git commit -m "Initialise order-sync from template"`, `git push` | `main` holds the renamed project, `uv.lock` and `.github/template.json` included |
| 9 | Create `stage` | Local | `git push origin main:stage` | The branch every pull request, Dependabot and the template sync target |
| 10 | Protect the branches | GitHub › Settings › Rules | A ruleset for `stage` and one for `main`: require pull requests and the `ci / Lint, types and tests` check; on `main` also `branch-rule / Source must be stage` and `version-bump / Version bumped` | Nothing reaches `main` except from `stage` |
| 11 | Turn on security and merging | GitHub › Settings | Dependabot security updates, **Allow auto-merge** | Dependabot pull requests merge once green |
| 12 | Add the sync secret | GitHub › Settings › Secrets | `TEMPLATE_SYNC_TOKEN` ([Updating from the template](docs/template/updating-from-the-template.md#setup)) | Template updates arrive as pull requests into `stage` |
| 13 | Build the first task | Local | A feature branch off `stage`, a task ([Adding a task](docs/template/adding-a-task.md)), a `CHANGELOG.md` entry, then a pull request into `stage` | The PR body fills itself; CI and the test report run |
| 14 | Release | GitHub › Actions | Bump `version` in `pyproject.toml` and add a `## [<version>]` CHANGELOG section, pull request `stage` → `main`, then run **Create Release** on `main` | Tag `v<version>` and a GitHub release with that CHANGELOG section ([Branches](docs/reference/development-commands.md#branches)) |

## Using the template

[Creating a project](docs/template/creating-a-project.md) · [Adding a task](docs/template/adding-a-task.md) ·
[Adding an interface](docs/template/adding-an-interface.md) · [Layers](docs/template/layers.md) ·
[Updating from the template](docs/template/updating-from-the-template.md)

## Layout

| Folder | Holds |
|---|---|
| `src/app_template/` | The application. Imports only point down: `main → interfaces → tasks → bootstrap → ops → services → utilities → core`. |
| `tests/` | `unit/` mirrors the package; `integration/` covers SQLite, locks, processes and HTTP; `helpers/` has fakes and builders. |
| `configs/` | JSON config: base, per environment, local overrides, per scope. |
| `scripts/` | `init_project.py` (rename a new project) and the start and scheduling scripts ([Running the app](docs/operations/running.md#scripts)). |
| `iac/` | Infrastructure as code (empty while the app deploys locally). |
| `docs/` | Operations, reference and template docs: start at [docs/INDEX.md](docs/INDEX.md). |

## Checks

The same checks run in CI on every pull request; [Development commands](docs/reference/development-commands.md)
lists them.

## License

[MIT](LICENSE)
