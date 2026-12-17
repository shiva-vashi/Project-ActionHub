---
title: Releasing
last_updated: 2026-12-12
---

# Releasing

[Docs](../INDEX.md) › Operations › Releasing

A release is a `v<version>` tag on `main` (or, for a pre-release, on `stage`) and a GitHub release whose notes come
from `CHANGELOG.md`. **Create Release** (`.github/workflows/create-release.yml`) makes both, but only after the
version is bumped in a pull request: it checks the version, it does not change it. Pull requests into `main` must
increase `[project].version` from the base branch; **Version Bump** fails if it is unchanged, lower, or invalid.

## 1. Pick the version

Versions follow [Semantic Versioning](https://semver.org/), `MAJOR.MINOR.PATCH`, with no leading `v`:

| Change since the last release | Bump | Example |
|---|---|---|
| Only fixes | patch | `1.0.0` → `1.0.1` |
| New behavior, nothing breaks | minor | `1.0.1` → `1.1.0` |
| Something callers rely on changes or goes | major | `1.1.0` → `2.0.0` |
| A release candidate to try first | pre-release suffix | `1.1.0-rc.1`, `1.1.0-rc.2`, then `1.1.0` |

## 2. Bump it in a pull request

On a branch from `stage`:

1. **`pyproject.toml`:** set `version = "<version>"` under `[project]`. For a pre-release, use its base version
   (`1.1.0` for `1.1.0-rc.1`).
2. **`uv.lock`:** run `uv lock`, which records the new version (`Updated project-action-hub v1.0.1 -> v1.1.0`).
3. **`CHANGELOG.md`:** rename `## [Unreleased]` to `## [<version>] - <YYYY-MM-DD>` and put an empty
   `## [Unreleased]` above it. That section becomes the release notes; without one, the notes use `[Unreleased]`.

   ```markdown
   ## [Unreleased]

   ## [1.1.0] - 2026-12-12

   ### Added
   ...
   ```

4. Run the checks ([Development commands](../reference/development-commands.md)), commit the three files and open a
   pull request into `stage`.

## 3. Merge into `main`

After the bump is in `stage`, open a pull request from `stage` into `main` and merge it once its checks pass,
including **Version Bump** ([Branches](../reference/development-commands.md#branches)). A pre-release can skip this
and be cut from `stage`.

## 4. Run Create Release

**Actions › Create Release › Run workflow**:

| Input | Set to |
|---|---|
| `version` | the version from `pyproject.toml`, or a pre-release of it (`1.1.0-rc.1`) |
| `target_branch` | `main`; `stage` only for a pre-release |
| `title` | optional, default `v<version>` |
| `notes` | optional text above the CHANGELOG section |
| `generate_notes` | add GitHub's list of merged pull requests and contributors (default on) |
| `draft` | create the release as a draft to review before publishing |

It checks the inputs, runs **Build and Test** on the exact commit it will tag, then creates the tag and the release.

## When Validate inputs fails

| Error | Fix |
|---|---|
| `'<version>' is not a valid Semantic Version` | Enter `MAJOR.MINOR.PATCH` (`1.0.0`, `1.2.3-rc.1`): no `v`, no leading zeros. |
| `pyproject.toml has version X, not Y` | The branch you picked still has the old version. Bump it ([step 2](#2-bump-it-in-a-pull-request)) and merge it into that branch ([step 3](#3-merge-into-main)), then run it again. |
| `Tag vX already exists` | That version is released. Pick the next one and bump again. |
| `Stable releases can only be created from main` | Choose `main`, or release a pre-release (`<version>-rc.1`) from `stage`. |
