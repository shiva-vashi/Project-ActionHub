---
title: Task contract
last_updated: 2026-12-21
---

# Task contract

[Docs](../INDEX.md) › Reference › Task contract

ActionHub runs other apps' tasks through their command line. It knows nothing about any app's code. Each app
publishes a **task manifest** that lists its tasks and their inputs and says how to run them. While a task runs, the
app writes **progress events** to a file ActionHub chooses. This page defines both. It is version **1** of the
contract.

## Files

The official contract lives in this repository's `contract/` folder:

| File | What it is |
|---|---|
| `task-manifest.schema.json` | The JSON Schema of an app's `task-manifest.json` |
| `progress-event.schema.json` | The JSON Schema of one line of a run's events file |
| `validate.py` | Checks a manifest, an events file or `repos.json`, and builds a task's command line |
| `repos.json` | The onboarding list: every repository ActionHub reads tasks from |
| `repos.schema.json` | The JSON Schema of `repos.json` |
| `CHANGELOG.md` | What changed in each contract version |

Every onboarded repository keeps a copy of the first three files in its own `contract/actionhub/` folder, so its unit
tests run on their own. The copies are never edited in place: the `actionhub-sync` skill copies the official files
over them.

## How a run works

```mermaid
sequenceDiagram
    autonumber
    participant Hub as ActionHub
    participant Repo as App repository
    participant CLI as App command line

    Hub->>Repo: On reload, read task-manifest.json
    Hub->>Hub: Check it against the official schema and save a copy
    Hub->>Hub: On queue, check the inputs against the task's schema
    opt exclusive task
        Hub->>Hub: Keep it queued while another exclusive task of the repository runs
    end
    Hub->>Hub: On run, build the command line from the copy
    opt exclusive task
        Hub->>Hub: Take the repository's run lock
    end
    Hub->>+CLI: Start it in invoke.cwd, without a shell, with ACTIONHUB_RUN_ID and ACTIONHUB_EVENTS_FILE
    loop while it runs
        CLI-->>Hub: Progress events, one JSON line each
        Hub->>Hub: Check and store each line
    end
    alt cancel or timeout
        Hub->>CLI: Kill it and every process it started
    end
    CLI-->>-Hub: Exit code
    Hub->>Hub: Map the exit code to the run's outcome
```

## How ActionHub reads the repositories

ActionHub finds the contract in the folder `hub.contract_dir` names (`contract` by default; see
[Configuration](configuration.md#hub)). On first use, and on every reload, it:

1. Reads `repos.json` and checks it with `validate.py repos`.
2. Reads each repository's manifest at `path` / `manifest`.
3. Checks the manifest with `validate.py manifest`, and checks that its `app.name` matches the `name` in `repos.json`.

A repository it can't use stays in the list with its problems and no tasks. The other repositories load as usual.
These make a repository unusable:

- `path` isn't absolute.
- `manifest` points outside the repository.
- The manifest is missing, isn't JSON, or breaks the contract.
- The manifest's `app.name` differs from the repository's `name`.

A broken `repos.json` or a missing `validate.py` stops the whole load. So does a repository `name` that contains `/`,
or is `.` or `..`: the web UI and the API address a repository as `/repos/<name>`, and no escaping gets those through
their routing or past a browser. Any other character is fine; links escape it. A reload that fails keeps the repositories
loaded before it.

Each load also copies every usable manifest to `<metadata_dir>/manifests/<repo>.json`, and removes the copies of
repositories that are no longer usable or listed. A run uses that copy, not the file in the repository, so a manifest
changed in the repository takes effect at the next reload.

Run `project-action-hub repos` to see what ActionHub reads. It exits `1` when any repository is unusable:

```text
Project-Rudra  (D:\Work\Orgs\shiva-vashi\Project-Rudra)
  Automated video pipeline: topics, script, voiceover, images, video, and YouTube upload.
  create-playlist          Create a playlist: topics.json, the YouTube playlist, and a gallery folder
  ...
```

## The task manifest

Each app commits `task-manifest.json` at its repository root. The app generates it from its own task registry, and a
unit test fails when the committed file is out of date.

| Field | Required | Meaning |
|---|---|---|
| `schema_version` | Yes | `"1"` |
| `app.name`, `app.description` | Yes | What ActionHub shows for the app |
| `invoke.command` | Yes | The program and fixed arguments, run from the repository root |
| `invoke.cwd` | No | The folder to run in, relative to the root (default `.`) |
| `invoke.dry_run_args` | No | Arguments added for a dry run, such as `["--dry-run"]` |
| `invoke.exit_codes` | No | What each exit code means; a code not listed means `failed` |
| `tasks[]` | Yes | Every task, described below |

Each task has these fields:

| Field | Required | Meaning |
|---|---|---|
| `name` | Yes | Lower case, digits and hyphens; unique within the app |
| `description` | Yes | What the task does |
| `argv` | Yes | The arguments that select the task, with placeholders |
| `inputs` | Yes | A JSON Schema object: `properties`, `required` and optional `x-rules` |
| `category` | No | A group to show the task under |
| `exclusive` | No | The task takes the app's run lock: ActionHub never runs two exclusive tasks of the app at once |
| `supports_dry_run` | No | The task honours `invoke.dry_run_args` |
| `prints_only` | No | The task prints an answer and exits, with no progress events |
| `timeout_seconds` | No | How long the command may run, in seconds; `0` means no limit. Absent: ActionHub's `tasks.timeout_seconds` |
| `retry` | No | Whether ActionHub may run the task again by itself after a failure. Absent: it may not ([Timeout and retry](#timeout-and-retry)) |

Every input needs a `type` and a `description`. An input is **required** when its name is in `required`. Every other
input is optional, and its `default` says what the app uses when it isn't given.

### Timeout and retry

Only the app knows how long a task should take, and whether running it twice does harm. So each task declares both:

```json
{
  "name": "build-kibana",
  "description": "Rebuild every app's saved objects from their definitions",
  "argv": ["build-kibana"],
  "inputs": {"type": "object", "properties": {}},
  "timeout_seconds": 300,
  "retry": {"safe": true, "max_attempts": 2}
}
```

- **`timeout_seconds`** is a guard against a command that hangs, not a target. Set it well above the longest normal run:
  the command is killed wherever it is.
- **`retry.safe`** (required in `retry`) is `true` only when running the task again with the same inputs, after it
  stopped **at any point**, does no harm. A task that uploads, sends or adds something isn't safe, unless it checks what
  is already done first. Neither is one that can leave a half-written file behind which its next run takes for a
  complete one.
- **`retry.max_attempts`** is the most attempts of one run, the first included: `2` or more. Absent: ActionHub's
  `tasks.max_attempts`. It needs `safe` to be `true`.

What ActionHub does after an attempt:

| The attempt | Declared `safe` | Not declared, or `safe` is `false` |
|---|---|---|
| timed out, `failed` or `crashed` | runs again while attempts are left | the run fails |
| `busy` | runs again while attempts are left | the same: the app did no work |
| `invalid_input` or `cancelled` | the run ends | the run ends |
| waited too long for the run lock | runs again while attempts are left | the same: the command never started |

A new attempt waits `tasks.retry_backoff_seconds`, doubled after each one. Every attempt counts, `busy` ones too. A run
gets `tasks.max_attempts` attempts, or `retry.max_attempts` when that is higher, and a `busy` attempt may use them all.
The other outcomes stop at `retry.max_attempts`.

A run whose own process dies (error code `abandoned`) is never run again by itself, whatever the task declares. You can
always run a task again yourself with **Run again**.

The manifest copy decides when an attempt fails, and again when the next one starts. So when a run is waiting for its
next attempt and the task isn't declared safe, because an older ActionHub queued it or the manifest changed, the run
fails with its last error instead of starting the command.

### Placing inputs on the command line

ActionHub builds the command line in this order:

1. `invoke.command`.
2. The task's `argv`, with its placeholders filled in:
   - `{name}` is replaced by the required input `name`.
   - `{name?}` is replaced by the optional input `name`, and dropped when it isn't given.
   - `{inputs_json}` is replaced by every given input as one JSON object.
3. Every other given input, by its `x-cli` flag:
   - `value`: the flag, then the value.
   - `switch`: the flag alone, when the input is true.
   - `list`: the flag, then every item.
4. `invoke.dry_run_args`, for a dry run.

An app whose flags each carry one input uses placeholders and `x-cli`. This is part of Project-Rudra's manifest:

```json
{
  "name": "create-playlist",
  "description": "Create a playlist: topics.json, the YouTube playlist, and a gallery folder",
  "argv": ["--create-playlist", "{name}"],
  "inputs": {
    "type": "object",
    "required": ["name"],
    "properties": {
      "name": {"type": "string", "description": "The playlist's name"},
      "tone": {"type": "string", "description": "The playlist's tone", "x-cli": {"flag": "--tone"}},
      "channel": {"type": "string", "description": "The channel folder", "x-cli": {"flag": "--channel"}}
    }
  },
  "exclusive": true,
  "supports_dry_run": true
}
```

With `name` set to `Ancient Temples` and `tone` set to `calm`, ActionHub runs
`uv run python main.py --create-playlist "Ancient Temples" --tone calm`.

An app made from the Python Repo Template takes every input as one JSON object:

```json
{
  "name": "word-count",
  "description": "Count the words in the input files matching a pattern and write word_counts.json",
  "argv": ["run", "word-count", "--params", "{inputs_json}", "--now"],
  "inputs": {
    "type": "object",
    "required": ["pattern"],
    "properties": {"pattern": {"type": "string", "description": "Which input files to count"}}
  },
  "supports_dry_run": true
}
```

### Rules the schema can't express

`validate.py manifest` checks these on top of the schema:

- Task names are unique.
- Every name in `required` is an input.
- Every placeholder names an input, and `{name}` is used only for a required input.
- Every input has a place on the command line: a placeholder, an `x-cli` flag, or `{inputs_json}`.
- An input placed by a placeholder has no `x-cli`.
- An `x-cli` switch is a boolean, and an `x-cli` list is an array.
- A task with `supports_dry_run` needs `invoke.dry_run_args`.
- A `prints_only` task isn't `exclusive`.
- `retry.max_attempts` is given only when `retry.safe` is `true`.

Rules between inputs that JSON Schema can't express, such as "`overwrite` needs `topic` or `playlist`", go in
`inputs.x-rules` as sentences. ActionHub shows them on the task's form.

## Progress events

ActionHub starts every run with two environment variables:

| Variable | Meaning |
|---|---|
| `ACTIONHUB_RUN_ID` | The run's ID. The app uses it as its own run ID where it can, so its logs match. |
| `ACTIONHUB_EVENTS_FILE` | The file to append progress events to. |

When `ACTIONHUB_EVENTS_FILE` isn't set, the app writes no events. A run started by hand behaves as it always did.

The app appends one JSON object per line. Every event has `schema_version`, `time`, `run_id` and `event`:

| `event` | When | Also needs |
|---|---|---|
| `run.started` | The run starts | — |
| `item.started` | Work on one item starts | `item.id`, `item.name` |
| `item.finished` | One item ends | `item.id`, `item.name`, `item.status` |
| `run.progress` | The count of finished items changes | `progress.done`, and `progress.total` when known |
| `log` | Anything worth showing on the run's page | `message` |
| `run.finished` | The run ends | `outcome` |

An example run that makes one video:

```json
{"schema_version": "1", "time": "2026-12-17T06:00:01+05:30", "run_id": "ah-20261217-0600-3f2a", "event": "run.started"}
{"schema_version": "1", "time": "2026-12-17T06:00:02+05:30", "run_id": "ah-20261217-0600-3f2a", "event": "item.started", "item": {"id": "trk-1a2b3c4d5e6f7a8b", "name": "Kailash at dawn"}}
{"schema_version": "1", "time": "2026-12-17T06:41:17+05:30", "run_id": "ah-20261217-0600-3f2a", "event": "item.finished", "item": {"id": "trk-1a2b3c4d5e6f7a8b", "name": "Kailash at dawn", "status": "succeeded"}, "progress": {"done": 1, "total": 1}}
{"schema_version": "1", "time": "2026-12-17T06:41:18+05:30", "run_id": "ah-20261217-0600-3f2a", "event": "run.finished", "outcome": "succeeded"}
```

Events are best effort. The **exit code decides** how a run ended, through the manifest's `invoke.exit_codes`. A run
killed before `run.finished` still ends by its exit code.

## Running a repository task

Queue a run with `project-action-hub run-repo REPO TASK -p key=value ...` (see
[Running the app](../operations/running.md#console)), with a task's form in the web UI, or with the API's
`POST /repos/{repo}/tasks/{task}` ([Running the app](../operations/running.md#api)). Each calls
`tasks.queue_repo_task()`; `repo-task` itself can't be queued by name. Before anything is stored, ActionHub checks that the repository
is usable, the task exists, the inputs fit the task's `inputs` schema (types, enums, ranges) and `build_argv`, and a
dry run is asked only of a task with `supports_dry_run`.

A run of an `exclusive` task stays queued, without taking a lock slot, while another `exclusive` task of the same
repository is running; other repositories' runs pass it ([Tasks](../operations/tasks.md#order-and-slots)).

A worker then runs it in its own process:

1. It reads the repository's manifest copy and builds the command line with `validate.py`'s `build_argv`.
2. For an `exclusive` task, it takes the repository's run lock: a backstop, normally free by then.
3. It starts the command in `invoke.cwd` (which must stay inside the repository), never through a shell. The command
   gets [its own environment](#the-commands-environment). Its output goes to `stdout.txt` and `stderr.txt`, and its
   events to `events.jsonl`, all in the run's output folder (`<output_dir>/<run_id>/`).
4. While it runs, ActionHub reads each new whole line of the events file and checks it with `event_problems`. A line
   that breaks the contract, or carries another run's ID, is skipped and logged as a warning on the run's page, in
   its place among the events' own log lines. If the database or the events file can't be used for a moment, the
   command keeps running: ActionHub logs one warning in the run's log and tries again at the next poll, so events
   are still recorded once and in order.
5. A cancel, or the run's timeout (the task's `timeout_seconds`, else `tasks.timeout_seconds`), kills the command and
   every process it started. The timeout counts from the moment the command starts, so waiting in the queue or for the
   repository's run lock never shortens it. The wait for the run lock has the same limit of its own. While
   the command runs, its process ID is kept in `<metadata_dir>/locks/runs/<run_id>.pids`, so if the worker has to
   kill the run's process after the cancel grace period, it kills the command too
   ([Tasks](../operations/tasks.md#stopping-a-run-by-force)).
6. The exit code goes through `invoke.exit_codes`. A code not listed means `failed`; a manifest without `exit_codes`
   means `succeeded` for `0`.

| Outcome | The run |
|---|---|
| `succeeded` | succeeds. Its result holds `repo`, `task`, `exit_code`, `outcome`, `done` and `total`, and for a `prints_only` task the command's `output` (up to 64 KiB) |
| `cancelled` | is cancelled |
| `busy` | is retried while attempts are left (error code `repo_busy`), else fails |
| `failed`, `crashed`, `invalid_input` | is retried after `failed` or `crashed` when the task [allows it](#timeout-and-retry), else fails with error code `repo_failed`, `repo_crashed` or `repo_invalid_input`, and the end of the command's standard error: its last 500 characters, from the start of a line when one starts there |
| timeout | is retried when the task [allows it](#timeout-and-retry), else fails with error code `timeout`. The error says which limit applied: the manifest's or ActionHub's |

Inputs that no longer fit the manifest copy fail the run with `repo_invalid_input`. A missing program or working
folder fails it with `repo_not_found`.

### The command's environment

The command gets ActionHub's environment variables, with these changes:

| Variable | Change |
|---|---|
| `ACTIONHUB_RUN_ID`, `ACTIONHUB_EVENTS_FILE` | Set for the run ([Progress events](#progress-events)) |
| `APP_ENV`, `APP_CONFIG_DIR`, `APP_SECRETS_FILE`, `APP__*` | Removed: they are ActionHub's own settings |
| `VIRTUAL_ENV`, `VIRTUAL_ENV_PROMPT` | Removed: they name ActionHub's virtual environment |
| `UV_PROJECT_ENVIRONMENT` | Removed when it names ActionHub's virtual environment, else kept |
| `PATH` | The scripts folder of ActionHub's virtual environment is removed. The other entries keep their order |
| `PYTHONIOENCODING` | Set to `utf-8`, unless it's already set |

So a manifest whose `invoke.command` starts with plain `python` gets the machine's Python, the first one on `PATH`,
even though `uv run` puts ActionHub's own first. That Python must have the packages the app needs; `uv run python`
uses the app's own environment instead.

ActionHub reads `stdout.txt` and `stderr.txt` as UTF-8. `PYTHONIOENCODING` makes Python commands write them that way,
where Windows would use its own code page. It doesn't change how the app reads its files. A command that isn't Python
must write UTF-8 itself, or its non-ASCII characters can show as `�`.

The run's progress is kept in the database (see [Tasks](../operations/tasks.md#tables)): `done` and `total` from the
latest `progress`, every item with its status and error, the `run.finished` outcome, and a log line for every event
message and error. `project-action-hub show RUN_ID` prints it, the web UI's run page shows it live, the API's `GET /runs/{run_id}`
returns it as `progress`, and `tasks.repo_progress()` returns it to any interface. A new attempt starts its progress afresh.

What the command printed is on the run's page too, and `project-action-hub output RUN_ID` and the API's
`GET /runs/{run_id}/output/{stdout|stderr}` return it in full ([Running the app](../operations/running.md#web-ui)).

Recording progress never decides how a run ends. If the database still refuses it when the command ends, the run
ends by the exit code all the same, but its progress is incomplete (`done` and `total` in the result may be `null`),
and the run's log says how many entries were not recorded.

## Versions

The contract version is the `schema_version` in every manifest and event.

- **A compatible change keeps the version.** Examples: a new optional field, or a new `event` value ActionHub can
  ignore.
- **A breaking change makes the next version.** Examples: a field removed, renamed or made required. ActionHub keeps
  accepting the previous version until every onboarded app has moved.

Record every change in `contract/CHANGELOG.md`, then run the `actionhub-sync` skill to copy it to every repository.

## Onboarding a repository

Two personal skills in `~/.claude/skills/` do the work:

| Skill | Run it | What it does |
|---|---|---|
| `actionhub-onboard` | In the repository to onboard | Declares the tasks' inputs, generates the manifest, adds progress events and contract tests, copies the contract, and adds the repository to `contract/repos.json` |
| `actionhub-sync` | Anywhere | For every repository in `repos.json`: copies the official contract, regenerates the manifest, runs the contract tests, and reports what's out of date |

Neither skill creates branches or commits.
