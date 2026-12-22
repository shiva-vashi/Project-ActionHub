---
title: Updating from the template
last_updated: 2026-12-22
---

# Updating from the template

[Docs](../INDEX.md) › Template › Updating from the template

A project created from the template shares no git history with it, so template fixes don't arrive on their own. They
come as a **pull request from the template**, opened monthly by `.github/workflows/template-sync.yml`
([AndreasAugustin/actions-template-sync](https://github.com/AndreasAugustin/actions-template-sync) v2.6.0, pinned
by commit). The workflow skips itself in the template repository.

## Setup

The template is private, so the workflow needs a token, kept as the secret **`TEMPLATE_SYNC_TOKEN`**. It reads the
template, and pushes the sync branch and opens the pull request in the project. The project's own `GITHUB_TOKEN`
can't do this: it can't read another private repository, and it can't push changes to `.github/workflows/`.

1. Create a **fine-grained personal access token** (GitHub › Settings › Developer settings › Fine-grained tokens):
   - Resource owner: `shiva-vashi`; expiry: up to a year (put a reminder in the calendar).
   - Repository access: *Only select repositories*: `python-repo-template` and the project (or every project).
   - Permissions: **Contents** read and write, **Pull requests** read and write, **Workflows** read and write
     (Metadata read is added for you). The token only reads the template; write access there is never used.
2. Add it to the project: **Settings › Secrets and variables › Actions › New repository secret**, named
   `TEMPLATE_SYNC_TOKEN` (or once, as an organization secret shared with the projects).
3. Run the workflow once from **Actions › Template sync › Run workflow** to check it.

An organization that prefers not to tie the token to a person can use a GitHub App with the same permissions,
installed on the template and the projects, and pass its token (from `actions/create-github-app-token`) instead.

## How it works

1. The workflow pulls `main` of `shiva-vashi/python-repo-template` into a new branch made from the project's
   `stage`, which the pull request targets. With unrelated histories,
   every file the template has comes in as the template's version.
2. **Remap:** the template's package arrives as `src/app_template/`. A hook runs
   `scripts/init_project.py --remap`, which reads the project's names from `.github/template.json`, moves those
   files onto `src/<package>/` and renames `app_template` and `app-template` in every pulled file. Then
   `ruff format .` runs, because the names change line lengths.
3. Every path in `.templatesyncignore` is put back as the project has it.
4. It commits and opens one pull request, labelled `template-sync`, and closes older open sync pull requests.
   CI runs on it like on any other.

## Reviewing a sync pull request

The diff shows the template's version of every shared file, so it shows two things: the template's changes, and
**the project's own edits to shared files, reverted**.

- Read the template's `CHANGELOG.md` (on GitHub, since the project keeps its own) for what changed and why.
- Restore the project's own edits the diff reverts: on the branch, `git checkout origin/main -- <file>`, or fix
  the hunks by hand.
- Port tooling and dependency changes to `pyproject.toml` by hand (it's ignored), then `uv lock`.
- Files the template deleted stay in the project: delete them on the branch if the changelog says so.
- If CI's formatting check fails, run `uv run ruff format .` on the branch.
- Merge it. Closing it skips that update; the next run offers the template's newer changes again.

## What's ignored

`.templatesyncignore` lists the paths the sync never changes, because they belong to the project. Each line is a
git pathspec: a folder name covers everything in it, and `*` also matches `/`.

| Path | Why |
|---|---|
| `README.md`, `CHANGELOG.md`, `LICENSE`, `.github/CODEOWNERS`, `.github/template.json` | the project's description, history, licence, owners and names |
| `pyproject.toml`, `uv.lock` | the project's dependencies; tooling changes are ported by hand |
| `configs/config.*.json`, `configs/scopes`, `configs/secrets.template.json` | the project's settings and secret keys (`config.json`, which lists every key, is synced) |
| `src/*/bootstrap.py`, `src/*/tasks.py`, `src/*/ops/*`, `src/*/services/*`, `src/*/utilities/*`, `src/*/resources/*` | the project's features and wiring. `src/*/tasks.py` keeps the template's single file out; the template has no `tasks/`, so the sync leaves ActionHub's package alone |
| `tests/unit/ops`, `tests/unit/test_tasks.py`, `iac` | the project's tests and infrastructure |

Everything else is shared and synced: `core/`, `interfaces/`, `main.py`, the shared tests, `docs/`, `scripts/`,
`.github/workflows/` and the tool configs. Add the project's own paths at the end of the file. The sync never
changes `.templatesyncignore` itself, so a project keeps its own list; copy new template entries by hand.
