---
name: actionhub-sync
description: Keep every repository onboarded to ActionHub, the shared task portal (local clone D:\Work\Orgs\shiva-vashi\Project-ActionHub), in step with its task contract. For each repo in ActionHub's contract/repos.json it copies the official contract files into contract/actionhub/, regenerates task-manifest.json, checks it against the official schema, runs the repo's contract tests, and reports a table of what is current, stale or failing. Use when the user asks to sync, update, refresh or check ActionHub repos, task manifests or the task contract across all repos, or after the contract changes. Onboarding a new repo belongs to the actionhub-onboard skill.
---

# Sync the ActionHub task contract across repositories

The official contract and the onboarding list live in ActionHub, read fresh every time:

| What | Where |
|---|---|
| The official files | `D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract/` |
| The onboarding list | `D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract/repos.json` |
| What changed between versions | `D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract/CHANGELOG.md` |

This skill changes only two kinds of file in each repository:
- the copies in `contract/actionhub/`
- the generated `task-manifest.json`

It never edits a repository's code, tests or docs. When a repository needs a code change, it reports it and stops for
that repository. Never create or switch branches, and never commit, unless told.

## 1. Read the list

Check the list first:

```bash
C="D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract"
uv run --no-project --with jsonschema python -I "$C/validate.py" repos "$C/repos.json"
```

Stop if it reports problems. Read `repos.json`. If it has no repositories, say so and suggest the
`actionhub-onboard` skill.

## 2. For each repository

Work through the repositories one at a time. Record one result row per repository, even when a step fails.

1. **Check it's there.** Confirm `path` exists and is a git repository. Run `git status --short` and note uncommitted
   changes to `contract/actionhub/` or the manifest. Never overwrite those without asking.
2. **Copy the contract.** For each of `task-manifest.schema.json`, `progress-event.schema.json` and `validate.py`:
   - compare the official file with the repository's copy (`cmp -s`)
   - copy it over when they differ, preserving nothing of the old copy

   Record the file as `same`, `updated` or `added`.
3. **Regenerate the manifest.** Run the entry's `generate` command from the repository root. Then compare the manifest
   with the committed version (`git diff --stat -- <manifest>`) and record `current` or `regenerated`.
4. **Check the manifest against the official schema:**

   ```bash
   uv run --no-project --with jsonschema --with rfc3339-validator python -I "$C/validate.py" manifest "<path>/<manifest>"
   ```

   Record `valid`, or the problems.
5. **Run the contract tests.** Run the entry's `test` command from the repository root (in the background when it may
   take over two minutes). Record `pass`, or the failing tests with their first error line.
6. **Compare schema versions.** Read `schema_version` from the manifest. When it's older than the official contract,
   record the change the repository needs, taken from `contract/CHANGELOG.md`.
7. **Look for undeclared timeouts and retries.** List the manifest's tasks without `timeout_seconds` or without `retry`.
   Both are optional, so this isn't a failure: a task without `retry` is never run again after a failure, and one
   without `timeout_seconds` gets ActionHub's `tasks.timeout_seconds`, which may be no limit.

## 3. Report

Show one table:

| Repo | Contract copy | Manifest | Schema | Contract tests | Needs |
|---|---|---|---|---|---|
| Project-Rudra | updated (validate.py) | regenerated | valid | pass | — |

Below the table, add:

- **For each repository that needs work:** what failed and the fix, in one or two lines. A failing manifest or test
  usually means the repository's code must change. Suggest running `actionhub-onboard` in it, or ask whether to fix it
  here.
- **Tasks that declare no `timeout_seconds` or `retry`,** per repository, in one line each. They are declared in the
  repository's task registry, never in the manifest by hand. Suggest values only after reading what the task does, and
  let the user decide.
- **Every file the sync changed, per repository**, so the user can review and commit them.

Commit nothing.

## Notes

- Paths contain spaces: always quote them.
- On Windows use forward slashes in Bash.
- A repository whose `path` is missing, or that isn't a git repository, is reported as `missing`, not skipped
  silently.
- Run the official `validate.py` from ActionHub for step 4, not the repository's copy, so a stale copy can't pass a
  manifest the official contract refuses.
