---
title: Creating a project
last_updated: 2026-12-13
---

# Creating a project

[Docs](../INDEX.md) › Template › Creating a project

How to start a new app from this template. `scripts/init_project.py` does the renaming.

## 1. Create the repository

The template is `shiva-vashi/python-repo-template` (private, marked as a template). On GitHub, **Use this template ›
Create a new repository**, or:

```powershell
gh repo create shiva-vashi/<project> --private --template shiva-vashi/python-repo-template --clone
```

The new repository starts with one commit and no link to the template's history (see
[Updating from the template](updating-from-the-template.md) for pulling later changes in).

## 2. Rename the app

Pick the names, e.g. project `order-sync` (the command too) and package `order_sync` (the default: the name with
`_` for `-`). Preview, then run:

```powershell
uv run --no-project python scripts/init_project.py --name order-sync --owner @shiva-vashi/orders --dry-run
uv run --no-project python scripts/init_project.py --name order-sync --owner @shiva-vashi/orders
```

| Option | Does |
|---|---|
| `--name` | project and command name: lowercase, digits, single dashes |
| `--package` | import package (default from `--name`); not a keyword or a standard library module |
| `--owner` | the `CODEOWNERS` owner: a user or `@org/team` |
| `--holder` | the `LICENSE` copyright holder (default: keep `Shiva-Vashi`) |
| `--dry-run` | list the changes, write nothing |
| `--force` | run on a dirty git tree, or outside git |
| `--no-uv` | skip `uv lock`, `uv sync` and `ruff format .` at the end |

It refuses to run twice (it writes `.github/template.json`) and refuses uncommitted changes unless `--force`.

| What | Template value | Becomes |
|---|---|---|
| Package folder and imports | `src/app_template/`, `app_template` | `src/<package>/`, `<package>`, in every text file |
| Project and command | `app-template` | `<name>`: `pyproject.toml`, `PROG_NAME`, docs, `scripts/*.ps1` |
| App and service name | `app_template` | `<package>`: `app.name`, `logging.service_name` |
| README title, owner, licence | `# app_template`, `@OWNER`, `Copyright (c) <year> Shiva-Vashi` | `# <name>`, `--owner`, this year and `--holder` |
| `CHANGELOG.md` | the template's history | an empty `[Unreleased]` section |
| Template names kept | `.github/template.json` | `{"template", "name", "package"}`: read by the [template sync](updating-from-the-template.md) |

The script leaves alone the files that describe the template (this page, *Updating from the template*, the sync
workflow, the script and its tests). It then runs `uv lock`, `uv sync` and `ruff format .` (the new names change
line lengths).

**Environment variables keep the `APP_` prefix** (`APP_ENV`, `APP_CONFIG_DIR`, `APP__SECTION__KEY`): every
project reads the same names, so the docs, scripts and the template's code stay the same in every project. Each
app's environment is set per process (the start scripts and the scheduler set them), so two apps on one machine
don't clash. To change it anyway, edit the constants at the top of `core/config/loader.py`, then the docs and tests
that name them.

## 3. Configure

```powershell
Copy-Item configs\config.local.example.json configs\config.local.json
Copy-Item configs\secrets.template.json configs\secrets.json
```

Edit `config.local.json` for this machine (it's gitignored and read only in `dev`), and put this machine's secrets in
`secrets.json` (it's gitignored and read in every environment): see
[Configuration](../reference/configuration.md#secrets).

## 4. Run the checks

```powershell
uv run python -m pre_commit install
uv run ruff check .
uv run ruff format --check .
uv run python -m mypy
uv run python -m pytest --cov
uv run python -m order_sync run word-count --now
```

All must pass before the first commit; CI runs the same checks
([Development commands](../reference/development-commands.md)). Then commit everything, `uv.lock` and
`.github/template.json` included.

## 5. Finish the repository

- Update `README.md`'s description and status.
- Create the `stage` branch from `main` and push it (`git push origin main:stage`). Dependabot, the template sync
  and every pull request target it ([Branches](../reference/development-commands.md#branches)).
- In **Settings**: add a ruleset for `stage` and one for `main` (pull requests, the `ci / Lint, types and tests` check,
  and on `main` also `branch-rule / Source must be stage` and `version-bump / Version bumped`), and turn on
  Dependabot security updates and **Allow auto-merge**.
- Add the `TEMPLATE_SYNC_TOKEN` secret so template updates arrive
  ([Updating from the template](updating-from-the-template.md#setup)).
- Remove the `word-count` example once the first real task exists, or keep it as a reference
  ([Adding a task](adding-a-task.md)).
