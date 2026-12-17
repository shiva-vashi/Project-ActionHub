# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **Version bump check:** pull requests into `main` now fail unless `[project].version` in `pyproject.toml` is a
  higher `MAJOR.MINOR.PATCH` version than on the base branch. The result appears in the pull request's checks
  section; see [Releasing](docs/operations/releasing.md).
- **Release guide:** [Releasing](docs/operations/releasing.md) covers picking the version, bumping
  `pyproject.toml`, `uv.lock` and `CHANGELOG.md` in a pull request, merging `stage` into `main` and running
  **Create Release**, with a fix for each of its errors. Every *Validate inputs* error in `create-release.yml` now
  ends with a link to that page on the branch being released.
- **Checks in the pull request body:** the pull request template has a new **Checks** section, between
  `<!-- pr-body:checks:start/end -->` markers, that CI fills in with one box per check for the latest commit: ruff
  lint and format, mypy, tests with coverage, actionlint, CodeQL, Dependency Review, the dependency audit and the
  source-branch rule, plus whether `CHANGELOG.md` has a new entry and whether a page under `docs/` changed. Each box
  shows ✅ passed, ❌ failed, ⏳ running or ➖ not run, with a link to its job, and resets on every push. Written by
  the shared repository's `scripts/pr_checks.py`. See [Pull request body](docs/reference/development-commands.md#pull-request-body).

### Changed

- **`Update pull request body` moved to its own workflow, `pr-body.yml`:** it now runs when a CI workflow starts or
  finishes for a pull request (`workflow_run`), instead of on the push, so it can report the checks. It also updates
  pull requests from forks and Dependabot, which it used to skip: their bodies get the checks section appended.
  `create-pr.yml` now only runs by hand. The four checklist items CI now verifies left the template's **Checklist**,
  which keeps "New behavior has tests" and "No secrets committed". `pr-body.sh` keeps the template's
  `<!-- pr-body:... -->` markers when it fills a body. `pr-body.yml` only starts working once it is on `main`.
- **The workflows now call [shiva-vashi/shared-workflows](https://github.com/shiva-vashi/shared-workflows) at
  `@v1`:** `build-and-test.yml`, `audit.yml`, `create-release.yml` (with `python_version: "3.14"`),
  `actionlint.yml`, `codeql.yml`, `dependency-review.yml`, `enforce-branch-rule.yml`, `version-bump.yml`,
  `dependabot-auto-merge.yml`, `create-pr.yml` and `pr-body.yml` are short callers that keep their file and workflow
  names. `template-sync.yml` stays local. **Required checks are renamed** (a called workflow's check is
  `<caller job> / <job>`): `Lint, types and tests` is now `ci / Lint, types and tests`, `Source must be stage` is
  now `branch-rule / Source must be stage`, and `Version bumped` is now `version-bump / Version bumped`. Update the
  rulesets ([Branches](docs/reference/development-commands.md#branches)).

### Removed

- **`.github/scripts/pr-body.sh`:** the shared workflows bring their own copy.
- **`SECURITY.md`:** GitHub shows the organization's policy from `shiva-vashi/.github` instead. The template sync
  never deletes files, so **in a project, delete `.github/scripts/` and `SECURITY.md`** after the
  sync that brings this change.

## [1.0.0] - 2026-12-12

### Changed

- **A committed secret's error now points to `secrets.json`:** `'server.api_token' holds a secret, and this file is
  committed. Leave it empty here and put it in secrets.json or set APP__SERVER__API_TOKEN.`

- **`ci.yml` is now `build-and-test.yml`** (workflow "Build and Test"); the `Lint, types and tests` check keeps its
  name, so rulesets are unchanged. It also writes a coverage table to the run summary, and a new
  `Publish test report` job (the only one with write access) posts the `Unit test results` check
  (EnricoMi/publish-unit-test-result-action v2.26.0) and one coverage comment on each pull request that it keeps up
  to date (marocchino/sticky-pull-request-comment v4.0.0), both pinned by commit. Dependabot and fork pull requests
  skip them. The template sync never deletes files, so **in a project, delete `.github/workflows/ci.yml`** after
  the sync that brings `build-and-test.yml`.

### Added

- **README: "New project, end to end":** a Mermaid flowchart and a 14-step table (where, command, result) from
  creating the repository through the GitHub settings to the first pull request and release.
- **Pull request bodies are filled and kept current:** `create-pr.yml` also runs when a pull request is opened,
  reopened or gets new commits. Its new `Update pull request body` job writes the same body as **Create Pull
  Request** (the template with the branch's new CHANGELOG entries) when the body is empty or still the unedited
  template. On later pushes it rewrites only the CHANGELOG section, between the new
  `<!-- pr-body:changelog:start/end -->` markers, so the rest of the body stays as written. A body without the
  markers, and pull requests from forks and Dependabot, are left alone. `pr-body.sh` puts the markers in every body
  and has a new `--update <body-file>` mode. See [Development commands](docs/reference/development-commands.md#ci).
- **`configs/secrets.json`:** a gitignored file for this machine's secrets, read in every environment (unlike
  `config.local.json`, which is read only in `dev`). It may only set secret keys, sits after `config.local.json` and
  before the `APP__` variables, and `APP_SECRETS_FILE` can point to a copy outside the project. The committed
  `configs/secrets.template.json` lists every secret key with an empty value, to copy from; a test keeps it in step
  with `config.json`. The template is in `.templatesyncignore`, so each project keeps its own secret keys; **in a
  project, copy `configs/secrets.template.json` by hand** after the sync that brings this change. See
  [Configuration](docs/reference/configuration.md#secrets).
- **`stage` → `main` branch flow:** changes go into `stage` by pull request, and only `stage` merges into `main`.
  `enforce-branch-rule.yml` fails any other pull request into `main` (check `Source must be stage`). CI, the audit,
  CodeQL, Dependency Review and actionlint run on both branches; Dependabot's update pull requests and the template
  sync pull request target `stage`. See [Branches](docs/reference/development-commands.md#branches).
- **Security workflows:** `codeql.yml` (CodeQL for Python and the workflow files, `build-mode: none`, on pushes and
  pull requests to `main` and `stage` and every Monday), `dependency-review.yml` (fails a pull request that adds a
  dependency with a known high or critical vulnerability) and `actionlint.yml` (lints the workflow files when they
  change). CodeQL and Dependency Review are skipped in a private repository, where they need GitHub Advanced
  Security. See [Development commands](docs/reference/development-commands.md#ci).
- **Dependabot auto-merge:** `dependabot-auto-merge.yml` (dependabot/fetch-metadata v3) approves Dependabot pull
  requests into `stage` whose largest change is a patch or minor update and turns on auto-merge; major updates wait
  for a person. It needs **Allow auto-merge** and **Allow GitHub Actions to create and approve pull requests**.
- **Create Release:** `create-release.yml`, started by hand with a version and a branch, checks the version against
  `pyproject.toml` and that the tag is new, runs CI on the branch's tip, then tags it `v<version>` and creates a
  GitHub release from the CHANGELOG section. A version with a suffix such as `-rc.1` is a pre-release and may come
  from `stage`; stable releases only come from `main`. `build-and-test.yml` can be called by another workflow with a `ref`.
- **Create Pull Request:** `create-pr.yml`, started by hand, opens or updates a pull request whose body is the pull
  request template with the branch's new CHANGELOG entries under "What and why" (`.github/scripts/pr-body.sh`, which
  also previews a body locally). An optional `PR_TOKEN` secret lets CI run on the pull requests it opens.
- **Setup script (phase 6):** `scripts/init_project.py --name <project> --owner <@owner> [--package] [--holder]
  [--dry-run] [--force]` renames the package folder and imports, the project and command, `app.name`,
  `logging.service_name`, the README title, the `CODEOWNERS` owner and the `LICENSE` holder, resets the changelog,
  records the names in `.github/template.json`, then runs `uv lock`, `uv sync` and `ruff format .`. It refuses to
  run twice or on a dirty git tree. The `APP_` environment prefix is kept. An end-to-end test runs it on a copy of
  the template and runs every check there. See [Creating a project](docs/template/creating-a-project.md).
- **Template sync:** `.github/workflows/template-sync.yml` (actions-template-sync v2.6.0, pinned by commit) opens a
  monthly pull request from the template in each project, never in the template itself. Its hook runs
  `init_project.py --remap`, which moves the template's `src/app_template/` files onto the project's package and
  renames the names in them; `.templatesyncignore` keeps the project's own paths. It needs the
  `TEMPLATE_SYNC_TOKEN` secret. See [Updating from the template](docs/template/updating-from-the-template.md).
- **Operations scripts:** `start-worker.ps1`, `start-api.ps1`, `start-web.ps1` (and `start.sh`), and
  `register-scheduled-task.ps1`, which registers a Task Scheduler job that runs a task with `run <task> --now` on a
  schedule, or keeps the worker running from logon, with `-WhatIf`. See
  [Running the app](docs/operations/running.md#scripts).
- **Template guides (phase 5):** [Creating a project](docs/template/creating-a-project.md),
  [Adding a task](docs/template/adding-a-task.md), [Adding an interface](docs/template/adding-an-interface.md),
  [Layers](docs/template/layers.md) and [Updating from the template](docs/template/updating-from-the-template.md),
  linked from `docs/INDEX.md` and the README.
- **Interfaces (phase 4):** one `app-template` command (also `python -m app_template`); `main.py` only picks the
  interface. The **console** queues runs (`run`, with `--now` to run here or `--wait` for a worker), lists and shows
  them (`runs`, `queue`, `show`, `--json`), cancels and re-prioritises them, runs the **worker**, shows the config
  and backs up the database. The **API** (FastAPI) and the **web UI** (Jinja pages) do the same over HTTP, with
  `X-Tracking-ID` request tracking, a `Host` allow-list, an optional bearer token for the API and same-origin forms
  for the UI. See [Running the app](docs/operations/running.md).
- **Application layer:** `tasks.py` holds the task registry and what the interfaces call (`open_app`, `run_here`,
  `wait_for`, `run_worker`, `run_claimed`, `backup_database`); `bootstrap.py` builds the services.
- **Example feature:** the `word-count` task (`ops/reports/`, `services/files.py`, `utilities/text.py`) counts the
  words in input files in three tracked steps and supports a dry run.
- **`server` settings:** host, API and web ports, allowed hosts and the API token
  ([Configuration](docs/reference/configuration.md#server)).
- **Task engine (phase 3):** a SQLite-backed queue of task runs (`task_runs`, `task_steps`, numbered migrations)
  with priorities, per-run cancel and priority changes. A worker starts ready runs in priority order, one process
  per run, within `tasks.max_concurrent` OS file-lock slots (exclusive tasks take all of them; `tasks.lock_enabled`
  turns the slots off), with an optional start rate limit, retries with exponential backoff for retryable errors,
  timeouts, cooperative cancel with a grace period, abandoned-run and orphan detection, and hourly housekeeping.
  Tasks are declared with `TaskRegistry.task(...)` and record their steps with `ctx.step()`. See
  [Tasks](docs/operations/tasks.md) and the `tasks` settings in [Configuration](docs/reference/configuration.md).
- **Per-run log files:** a run's process writes `logs/runs/<run_id>.log` and `.jsonl`, so no two processes rotate
  the same file. See [Logging](docs/operations/logging.md#per-run-log-files).

- **Config (phase 2):** layered JSON config in `configs/`: `config.json` (every key), `config.<env>.json` for dev,
  stage and prod, a gitignored `config.local.json` read only in dev, `scopes/<scope>.json`, `APP__SECTION__KEY`
  environment variables, and caller overrides, in that order. Values are validated into typed settings; an unknown
  key, an invalid value or a secret in a committed file stops startup with the file and key at fault. Each value
  records the layer that set it, for `config show`. `APP_ENV` picks the environment and `APP_CONFIG_DIR` the
  folder. See [Configuration](docs/reference/configuration.md).
- **Runtime folders:** the `paths` section (`root`, `metadata_dir`, `input_dir`, `output_dir`, `logs_dir`),
  resolved to absolute paths, created when missing and checked for writing at startup.
- **Logging context:** `LogContext` carries the tracking ID, run, batch, scope, task and step IDs through every
  call; `span()` times a block and logs one event for it; plain `logging` lines inside a span carry the same IDs.
  Events go to the console, a daily `app.log` and a daily ECS `events.jsonl`, with stable error codes and a
  retryable flag that projects can extend. See [Logging](docs/operations/logging.md).
- **Project skeleton (phase 1):** a uv project on Python 3.14 with the `src/app_template/` package and its layers
  (`interfaces/console`, `interfaces/api`, `interfaces/web`, `ops`, `services`, `utilities`, `core`, `resources`),
  plus `main.py`, `tasks.py` and `bootstrap.py` placeholders.
- **Tooling:** ruff (lint and format), mypy in strict mode, pytest with branch coverage (80% minimum),
  a layer test (`tests/unit/test_layers.py`, standard library only) that keeps imports pointing down the layers
  and the interfaces independent of each other, and pre-commit hooks that run the same checks. The tools run as
  `python -m <tool>`, because Windows Application Control can block their `.exe` launchers.
- **CI:** a GitHub Actions workflow that runs lint, format, type and test checks (the layer test included) on every push and pull
  request; a report-only dependency audit (pip-audit); Dependabot for uv and GitHub Actions; issue forms, a pull
  request template and a `CODEOWNERS` placeholder.
- **Docs:** `docs/INDEX.md` and [Development commands](docs/reference/development-commands.md).

### Removed

- **`scripts/.gitkeep`:** the folder now holds the scripts.
- **pip-audit from the dev group:** the audit workflow already runs it in its own environment (`uvx`), so the
  lockfile drops from 69 to 50 packages.
