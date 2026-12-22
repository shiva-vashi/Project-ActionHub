---
name: actionhub-onboard
description: Onboard the current repository to ActionHub, the shared task portal (local clone D:\Work\Orgs\shiva-vashi\Project-ActionHub). Declares every CLI task's inputs (required or optional, type, default, description) in the repo's task registry, generates task-manifest.json from it, makes runs write ActionHub progress events, copies the task contract into contract/actionhub/, adds contract tests, and lists the repo in ActionHub's contract/repos.json. Use when the user asks to onboard a repo to ActionHub or the task portal, publish its tasks or task manifest, or make its tasks runnable from ActionHub. Keeping already onboarded repos in step belongs to the actionhub-sync skill.
---

# Onboard a repository to ActionHub

ActionHub runs other apps' tasks through their command line. Each app publishes a **task manifest** and writes
**progress events** while a task runs. The contract that defines both is ActionHub's, read fresh every time (it changes;
never work from memory of it):

| What | Where |
|---|---|
| The contract explained | `D:/Work/Orgs/shiva-vashi/Project-ActionHub/docs/reference/task-contract.md` |
| The official files | `D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract/` |
| The onboarding list | `D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract/repos.json` |

Follow the user's global rules throughout:
- Explore first, then show the plan and wait for confirmation. Onboarding always touches 3+ files.
- Keep diffs minimal.
- Follow `D:\Prompts\Coding\documentation.prompt.md` and `D:\Prompts\Coding\unit-tests.prompt.md`.
- Update `CHANGELOG.md` and the matching doc page, and bump its `last_updated`.
- Ask before adding a dependency.
- Never create or switch branches, and never commit, unless told.

## 1. Read the contract and the repository (read only)

1. Read `task-contract.md`, `task-manifest.schema.json`, `progress-event.schema.json` and `validate.py` in ActionHub.
2. Find the repository root (`git rev-parse --show-toplevel`). Read `CLAUDE.md`, `pyproject.toml`, `CHANGELOG.md` and
   the docs index.
3. Find where the CLI's tasks are declared. There are three kinds:

   | Kind | How to recognise it | Where inputs come from |
   |---|---|---|
   | **Template app** | `src/<pkg>/core/tasking/registry.py` with `TaskRegistry` and pydantic `params` models (Python Repo Template) | Each task's `params.model_json_schema()`; the console takes them as `run <task> --params <json> --now` |
   | **Own registry** | A registry of its own, such as Project-Rudra's `tasks.py` (`TASKS.task(...)` with argparse flags) | Not declared yet: the options are global argparse flags, and only the task bodies show which task reads which |
   | **Plain CLI** | Only argparse or typer commands | The commands and their options |

4. For every task, work out:
   - the arguments that select it (`argv`)
   - every input it reads, with its type, default, and whether it's required
   - whether it takes the run lock (`exclusive`), honours a dry run, or only prints an answer
   - how long its longest normal run takes, for `timeout_seconds`: well above that, or `0` when it has no sensible limit
   - whether running it again, after it stopped at any point, does no harm (`retry.safe`). Read what it uploads, sends,
     adds or deletes, and whether it checks what is already done. When in doubt, it isn't safe

   For an own registry, read each task body and the functions it calls to see which shared options it really uses.
5. Find how runs end and report progress:
   - the exit codes
   - the run ID option (Rudra: hidden `--run-id`; template: `--tracking-id`)
   - the app's own run, batch and item events (Rudra: `core/events.py`, `Category.RUN/BATCH/ITEM`, `item_result`)

## 2. Show the plan and wait

Show the user:

- **A table of tasks:** name, `argv`, category, `exclusive`, `supports_dry_run`, `prints_only`, `timeout_seconds`,
  `retry`. Give the reason for each timeout and each `safe`, and ask the user to confirm them: a wrong `safe` can upload
  something twice, and a timeout that is too short kills good runs.
- **For each task, its inputs:** name, type, required or optional, default, flag, and description.
- **Rules between inputs** that the schema can't express. These become `x-rules` sentences.
- **Where the declarations go.** They go in the registry itself, so the registry stays the one source of truth. Never
  hand-write the manifest.
- **The command that writes the manifest.** For example, a prints-only task `--describe-tasks` (own registry), or a
  `manifest` console command (template app).
- **How progress events are written.** Usually this is a small adapter: when `ACTIONHUB_EVENTS_FILE` is set, it maps
  the app's own run and item events to contract events. It also uses `ACTIONHUB_RUN_ID` as the app's run ID.
- **The tests to add**, from step 4.
- **The dev dependencies to add:** `jsonschema` and `rfc3339-validator`, which checks event times. Ask before adding
  them.
- **Any behaviour change.** For example, refusing an option the selected task doesn't take, where it's ignored today.
  Offer it as a separate yes or no; never slip it in.

Wait for the user's OK before editing.

## 3. Make the changes

1. **Declare the inputs** in the registry, using the registry's own idiom:
   - Template app: the inputs are already declared by the `params` models. Make sure every field has a `description`
     (`Field(description=...)`).
   - Own registry: add the declarations to the task decorator, for example `inputs=(TaskInput(...), ...)`. Build the
     argparse flags from them where that keeps one source of truth.
   - Either kind: declare each task's `timeout_seconds` and `retry` beside its inputs, as the user confirmed them. Leave
     `retry` out for a task that isn't safe to run again, and `timeout_seconds` out to use ActionHub's own limit.
2. **Generate the manifest** with the new command, and write `task-manifest.json` at the repository root (2-space
   indent, trailing newline).
   - `app.name` is the repository folder name.
   - `invoke.command` runs from the repository root, for example `["uv", "run", "python", "main.py"]` or
     `["uv", "run", "<console-script>"]`.
   - List every exit code the CLI returns in `invoke.exit_codes`.
3. **Write progress events.** When `ACTIONHUB_EVENTS_FILE` is set, append one event per line:
   - `run.started` and `run.finished` (with `outcome`) for every run
   - `item.started` and `item.finished` for every item
   - `run.progress` when the count of finished items changes
   - `log` for warnings and errors worth showing

   When the variable is unset, write nothing: runs started by hand must not change.
4. **Copy the contract**, unchanged: `task-manifest.schema.json`, `progress-event.schema.json` and `validate.py` into
   `contract/actionhub/`. Add `contract/actionhub/README.md` saying the files are copies from Project-ActionHub,
   updated only by the `actionhub-sync` skill.

## 4. Add the contract tests

Follow `D:\Prompts\Coding\unit-tests.prompt.md`. Import `contract/actionhub/validate.py` by path (`importlib.util`),
never from ActionHub's folder, so the tests run on their own. Cover these:

- **The manifest is valid:** `validate.manifest_problems(...)` is empty for the committed `task-manifest.json`.
- **The manifest is up to date:** it equals what the generator writes now. When it fails, the message names the
  command that rewrites it.
- **Every task's command line parses.** For each task, build sample inputs:
  - every required input, using a value of its type
  - every optional input set once

  Build the command line with `validate.build_argv(...)`. Drop `invoke.command`, then parse the rest with the app's
  real parser (argparse `parse_args`, or typer's `CliRunner` with `--help`-free arguments). Check the right task is
  selected and every value arrives.
- **Progress events are valid:** run a small task, or the adapter alone with fake app events, with
  `ACTIONHUB_EVENTS_FILE` pointing at a temporary file. `validate.event_problems(...)` must be empty, and the file must
  start with `run.started` and end with `run.finished`.
- **No events without the variable:** with `ACTIONHUB_EVENTS_FILE` unset, nothing is written.

## 5. Document

- Add a page, or a section of the CLI reference, that names `task-manifest.json` and the command that rewrites it.
  Give the page a `last_updated` header and link it from the docs index.
- Add a `CHANGELOG.md` entry under `[Unreleased]`.

## 6. Verify

Run the repository's own checks (see its `CLAUDE.md` or development-commands page): lint, format check, type check, and
the affected tests, then the full test suite. Also run
`uv run --no-project --with jsonschema --with rfc3339-validator python -I contract/actionhub/validate.py manifest task-manifest.json`.
Fix failures at the root cause. Never skip tests or silence checks.

## 7. Register the repository in ActionHub

Add or update the repository's entry in ActionHub's `contract/repos.json`:

```json
{
  "name": "<app.name>",
  "path": "D:/Work/Orgs/shiva-vashi/<folder>",
  "manifest": "task-manifest.json",
  "generate": ["<the command that rewrites the manifest>"],
  "test": ["<the command that runs only the contract tests>"],
  "onboarded": "<today, YYYY-MM-DD>"
}
```

Use forward slashes. Then run
`uv run --no-project --with jsonschema python -I D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract/validate.py repos D:/Work/Orgs/shiva-vashi/Project-ActionHub/contract/repos.json`.

ActionHub reads `repos.json` when it starts, so a running ActionHub doesn't see the new repository yet. Tell the user to
pick it up in one of these ways: press **Reload** on the portal's home page, call `POST /repos/reload` on the API
(`server.api_port` in ActionHub's config), or restart ActionHub. Don't start or restart it yourself.

## 8. Report

Report the following:
- the task table
- the files changed in each repository
- the check results
- anything left undone: a task you couldn't describe, a behaviour change the user declined, or a dependency they
  declined

Commit nothing.

## Notes

- Paths contain spaces in other repos: always quote them.
- On Windows use forward slashes in Bash.
- If the contract is missing something this repo needs, stop and propose a contract change in ActionHub instead of
  working around it. Contract changes follow the versioning rules in `task-contract.md`.
