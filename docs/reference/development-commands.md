---
title: Development commands
last_updated: 2026-12-22
---

# Development commands

[Docs](../INDEX.md) › Reference › Development commands

Every command runs from the repository root. `uv sync` installs the runtime packages and the `dev` group into
`.venv` from `uv.lock`.

The tools run as `python -m <tool>` rather than through their `.venv\Scripts\*.exe` launchers, which Windows
Application Control can block. ruff runs as its own signed binary.

| What | Command |
|---|---|
| Install or update the environment | `uv sync` |
| Install the git hooks (once) | `uv run python -m pre_commit install` |
| Run every hook on every file | `uv run python -m pre_commit run --all-files` |
| Lint | `uv run ruff check .` |
| Format (check only) | `uv run ruff format --check .` |
| Format (write) | `uv run ruff format .` |
| Type check (strict) | `uv run python -m mypy` |
| Layer rules only | `uv run python -m pytest tests/unit/test_layers.py` |
| Tests | `uv run python -m pytest` |
| Tests with coverage (fails under 80%) | `uv run python -m pytest --cov --cov-report=term-missing` |
| Unit tests only | `uv run python -m pytest tests/unit` |
| Skip the integration tests | `uv run python -m pytest -m "not integration"` |
| Add a runtime package | `uv add <package>` |
| Add a dev tool | `uv add --dev <package>` |
| Check `uv.lock` matches `pyproject.toml` | `uv lock --check` |

## CI

The workflows in `.github/workflows/`. Those marked *(shared)* are short callers of
[shiva-vashi/shared-workflows](https://github.com/shiva-vashi/shared-workflows) pinned at `@v1`, which holds the
jobs and their scripts, so a fix there reaches this repository with no change here. A called workflow's check is
named `<caller job> / <job>`.

| Workflow | Check name | Runs on | Does |
|---|---|---|---|
| `build-and-test.yml` *(shared)* | `ci / Lint, types and tests`, `ci / Publish test report` | every pull request, pushes to `main` and `stage` | the lint, format, type and test commands above, on Python 3.14; writes a coverage table to the run summary, and on pushes and pull requests publishes the `Unit test results` check and one coverage comment on the pull request that it keeps up to date |
| `windows-tests.yml` | `Tests on Windows` | every pull request, pushes to `main` and `stage` | the tests on `windows-latest`, on Python 3.14 from `uv.lock`: ActionHub is used on Windows, where file locks and killing processes have code of their own |
| `audit.yml` *(shared)* | `audit / pip-audit (report only)` | pull requests that change `pyproject.toml` or `uv.lock`, Mondays | reports known advisories in the runtime packages; never blocks |
| `codeql.yml` *(shared)* | `codeql / Analyze (python)`, `codeql / Analyze (actions)` | pull requests and pushes to `main` and `stage`, Mondays | CodeQL security scan of the code and the workflow files; results under **Security › Code scanning** |
| `dependency-review.yml` *(shared)* | `review / Dependency Review` | pull requests to `main` and `stage` | fails when a pull request adds a dependency with a known high or critical vulnerability |
| `version-bump.yml` *(shared)* | `version-bump / Version bumped` | pull requests to `main` | fails unless `[project].version` in `pyproject.toml` is higher than on the base branch |
| `actionlint.yml` *(shared)* | `lint / actionlint` | changes to `.github/workflows/` | lints the workflow files, `run:` scripts included |
| `enforce-branch-rule.yml` *(shared)* | `branch-rule / Source must be stage` | pull requests to `main` | fails unless the pull request comes from this repository's `stage` |
| `dependabot-auto-merge.yml` *(shared)* | `auto-merge / Auto-merge Dependabot PRs` | Dependabot pull requests to `stage` | approves patch and minor updates and turns on auto-merge; majors wait for a person |
| `create-pr.yml` *(shared)* | `pr / Create or update pull request` | by hand (**Actions › Create Pull Request**) | opens or updates a pull request with the template and the branch's new CHANGELOG entries |
| `pr-body.yml` *(shared)* | `body / Update pull request body` | when one of the workflows above starts or finishes for a pull request (from this repository, a fork or Dependabot) | fills an empty or unedited-template body, refreshes its CHANGELOG section and rewrites its checks section (see below) |
| `create-release.yml` *(shared)* | `release / Validate inputs`, `release / Build and test / Lint, types and tests`, `release / Publish release` | by hand (**Actions › Create Release**) | runs Build and Test (Python 3.14) on the branch's tip, tags it `v<version>` and creates a GitHub release from the CHANGELOG; each error links to [Releasing](../operations/releasing.md) |
| `template-sync.yml` | `Sync from the template` | the 1st of each month, in projects only | see [Updating from the template](../template/updating-from-the-template.md) |

CodeQL and Dependency Review are free on public repositories only. In a private repository without GitHub Advanced
Security they're skipped instead of failing.

### Pull request body

**Update pull request body** (`pr-body.yml`) runs each time `Build and Test`, `Workflow Lint`, `Dependency audit`,
`CodeQL`, `Dependency Review`, `Enforce Branch Rule` or `Version Bump` starts or finishes for a pull request. It rewrites two
generated sections of the body and leaves the rest (your testing notes, the ticked **Checklist** boxes) as written:

- **CHANGELOG:** the branch's new CHANGELOG entries, between `<!-- pr-body:changelog:start -->` and
  `<!-- pr-body:changelog:end -->`. A body that is empty or still the unedited template is filled first. To stop
  these updates, delete the two marker lines; a body you wrote from scratch has none.
- **Checks:** between `<!-- pr-body:checks:start -->` and `<!-- pr-body:checks:end -->`, one box per check for the
  latest commit, with a link to its job. A body without these markers (Dependabot's, or one written from scratch) gets
  the section appended.

| Box | Means |
|---|---|
| `[x] ✅` | passed |
| `[ ] ❌` | failed or was cancelled; also a branch with no new CHANGELOG entry |
| `[ ] ⏳` | queued or running, or a fork's run waiting for a maintainer's approval |
| `[x] ➖` | not run for this change (`actionlint` and the audit only run when their files change, `Source must be stage` and `Version bumped` only on pull requests into `main`), skipped (CodeQL and Dependency Review in a private repository), or no page under `docs/` changed |

Every push resets the boxes to ⏳ as the checks start again. Not-run checks are ticked, so a pull request whose checks
all pass shows its task list as complete. The boxes are for reading only: merges are still gated by the rulesets'
required checks, and the next update overwrites anything changed in the section. Don't edit the body while an update
is running: it would overwrite that edit.

`workflow_run` always runs `pr-body.yml` from the default branch (`main`), with a token that can edit pull requests,
so it only reads a pull request's files and never runs them. It starts working once it is on `main`. The checks it
lists are `CHECKS` in the shared repository's `scripts/pr_checks.py`; `workflow_run.workflows` in `pr-body.yml`
names the workflows it listens to, by their `name:`.

Preview the body for a branch, the CHANGELOG update to a body, or the checks section for a commit (Git Bash, with
`gh` signed in and shared-workflows cloned next to this repository):

```bash
bash ../shared-workflows/scripts/pr-body.sh origin/stage origin/<branch> > body.md
bash ../shared-workflows/scripts/pr-body.sh --update body.md origin/stage origin/<branch> > updated.md
python ../shared-workflows/scripts/pr_checks.py --repo <owner>/<repo> --sha <commit> --base origin/stage --body body.md
```

## Branches

| Branch | Takes | Protected by its ruleset with |
|---|---|---|
| `stage` | pull requests from feature branches, Dependabot and the template sync | a pull request, resolved conversations, `ci / Lint, types and tests` |
| `main` | pull requests from `stage` only | the same, plus `branch-rule / Source must be stage` and `version-bump / Version bumped` |

1. Branch from `stage`, push, and open a pull request into `stage` (or run **Create Pull Request**). Leave the
   body as the template: **Update pull request body** fills it with the branch's CHANGELOG entries and ticks the
   checks as they pass, on every push.
2. When `stage` is ready to release, open a pull request from `stage` into `main`.
3. Run **Create Release** on `main`. A pre-release (`1.1.0-rc.1`) can be cut from `stage` first. Bump the version
   in a pull request before either: [Releasing](../operations/releasing.md) has the steps.

Dependabot's security updates always target the default branch (`main`), not `stage`, so
`branch-rule / Source must be stage` fails on them: retarget the pull request to `stage`, or make `stage` the
default branch.

## Layer rules

`tests/unit/test_layers.py` reads every module's imports with the standard library's `ast` and fails on a broken
rule, so it runs with the rest of the tests. The rules are in `tests/helpers/layers.py`:

- Imports only point down this list: `main → interfaces → tasks → bootstrap → ops → services → utilities → core`.
  The package root (`project_action_hub/__init__.py`) may be imported by anything and imports nothing from the project.
- `interfaces.console`, `interfaces.api` and `interfaces.web` never import each other.
- The interfaces never use the task engine themselves, only through `tasks.py` ([Layers](../template/layers.md)).
- Every top-level module belongs to a layer: a new one fails the test until it's added to `LAYERS`.
- No relative imports.

## Test conventions

- `tests/unit/` mirrors `src/project_action_hub/` (and `tests/unit/scripts/` tests `scripts/`); `tests/integration/` holds
  tests marked `@pytest.mark.integration`.
- `tests/integration/test_init_project.py` copies the template, runs `scripts/init_project.py` in the copy and runs
  every check there (about 20 s; needs git, uv and uv's cache or the network). It skips itself in a project.
- Names: `test_<unit>_<scenario>_<expected>`. Body: Arrange / Act / Assert.
