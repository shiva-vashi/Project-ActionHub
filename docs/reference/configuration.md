---
title: Configuration
last_updated: 2026-12-21
---

# Configuration

[Docs](../INDEX.md) › Reference › Configuration

The app reads JSON files from `configs/` and validates them into typed settings (`src/project_action_hub/core/config/`).
A bad value, a missing key or a misspelt key stops the app at startup with the file and key that caused it.

## Layers

Later layers win.

| # | Layer | Committed | Read when |
|---|---|---|---|
| 1 | `configs/config.json` | yes | always: it holds **every** key |
| 2 | `configs/config.<env>.json` | yes | it exists for the environment (`dev`, `stage`, `prod`) |
| 3 | `configs/config.local.json` | no (gitignored) | the environment is `dev` and it exists |
| 4 | `configs/secrets.json` (or `APP_SECRETS_FILE`) | no (gitignored) | every environment, when it exists; secret keys only |
| 5 | `configs/scopes/<scope>.json` | yes | a scope is given (the file must exist) |
| 6 | `APP__<SECTION>__<KEY>` environment variables | — | set, e.g. `APP__LOGGING__LEVEL=DEBUG` |
| 7 | Overrides from the caller | — | e.g. CLI flags, passed as `{"logging.level": "DEBUG"}` |

- A layer can only change keys that `config.json` has. A key `config.json` lacks fails with
  `unknown key 'logging.levle' (every key must exist in config.json)`.
- Environment variable values are parsed as JSON when they can be: `21` is a number, `["a","b"]` a list, `DEBUG`
  text.
- Copy `configs/config.local.example.json` to `configs/config.local.json` for this machine's changes.

## Choosing the environment and the folder

| Variable | Default | Meaning |
|---|---|---|
| `APP_ENV` | `dev` | `dev`, `stage` or `prod` |
| `APP_CONFIG_DIR` | `<current folder>/configs` | where the config files are |
| `APP_SECRETS_FILE` | `<config folder>/secrets.json` | the secrets file; when set, it must exist |

The project folder is the config folder's parent: `paths.root` is relative to it.

## Secrets

A secret is a key whose name contains `password`, `secret`, `token`, `api_key`, `apikey`, `private_key` or
`webhook_url`. Committed files (layers 1, 2 and 5) may not hold one: it must be empty there.

Put this machine's secrets in `configs/secrets.json`. Start from the committed template, which lists every secret
key with an empty value:

```powershell
Copy-Item configs\secrets.template.json configs\secrets.json
```

- `secrets.json` is gitignored (so is a `secrets.json` in any folder) and is read in **every** environment.
- It may only set secret keys. Any other key fails with `'logging.level' isn't a secret, and secrets.json holds only
  secrets`: put it in an environment file, or in `config.local.json` on a dev machine.
- To keep it outside the project, for example on a server, set `APP_SECRETS_FILE` to its path. The file must then
  exist, and `configs/secrets.json` is not read.
- An environment variable (`APP__SERVER__API_TOKEN`) still wins over the file. `config.local.json` can also hold a
  secret on a dev machine, but `secrets.json` wins over it. A `webhook_url` is refused there: only `secrets.json` or an
  `APP__` variable may hold one.
- `config show` masks secret values and names the file that set them.

**Adding a secret:** add the key with `""` to `configs/config.json` (and to its model, see below), and add it with
`""` to `configs/secrets.template.json`. A test fails when the template and `config.json`'s secret keys differ, or
when the template holds a value.

## Settings

### `app`

| Key | Meaning |
|---|---|
| `name` | The app's name |

### `paths`

`root` is relative to the project folder; the other folders are relative to `root`. Any of them can be absolute.
At startup every folder is created when missing and checked for writing; a failure names the setting and folder.

| Key | Default (`config.json`) | Holds |
|---|---|---|
| `root` | `.` | the base for the folders below |
| `metadata_dir` | `var/metadata` | the SQLite database, lock files (`locks/`, with each repository's run lock in `locks/repos/`) and the manifest copies (`manifests/`) |
| `input_dir` | `var/input` | files the app reads |
| `output_dir` | `var/output` | files the app produces; a repository task run's `events.jsonl`, `stdout.txt` and `stderr.txt` go in `<run_id>/`, which the worker [deletes](../operations/tasks.md#housekeeping) once the run is gone. Don't share it between two `metadata_dir`s |
| `logs_dir` | `var/logs` | log files: see [Logging](../operations/logging.md) |

### `logging`

| Key | Default (`config.json`) | Meaning |
|---|---|---|
| `level` | `INFO` (`DEBUG` in dev) | lowest level written: `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `console_format` | `text` (`json` in stage and prod) | the console's format: `text` or `json` (ECS) |
| `retention_days` | `14` (`30` in prod) | daily log files kept |
| `service_name` | `Project-ActionHub` | ECS `service.name`: tells apps apart in a shared log index; the repo name, as Metrics-Nest expects |
| `quiet_loggers` | `["httpx", "httpcore", "uvicorn.access"]` | library loggers kept at `WARNING` and above |

### `tasks`

How the worker runs queued tasks: see [Tasks](../operations/tasks.md).

| Key | Default (`config.json`) | Meaning |
|---|---|---|
| `lock_enabled` | `true` | use lock slots; `false` starts every ready run at once |
| `max_concurrent` | `2` | lock slots: runs that execute at once (an exclusive run takes all). Two `exclusive` tasks of one repository never run together, whatever this is |
| `rate_limit_per_minute` | `0` | most runs started in any 60 seconds; `0` = no limit |
| `max_attempts` | `3` | attempts for a retryable failure (a task can override it). A repository's task uses them after a `busy` exit, and after a timeout, failure or crash only when its manifest [says that's safe](task-contract.md#timeout-and-retry) |
| `retry_backoff_seconds` | `30` | wait before the first retry; doubles each attempt |
| `timeout_seconds` | `0` | a run longer than this is terminated (a task can override it); `0` = none. For a repository's task it applies when the manifest declares no [`timeout_seconds`](task-contract.md#timeout-and-retry); the run enforces it itself and kills its command's process tree |
| `poll_seconds` | `2` | how often the worker checks the queue and its runs |
| `cancel_grace_seconds` | `30` | how long a cancelled running run has to stop before it is terminated. A repository task run stops its command within a second of the cancel |
| `history_keep_days` | `30` | days a finished run is kept in the database, and then its [output folder](../operations/tasks.md#housekeeping) in `output_dir` |

### `server`

Where the API and the web UI listen: see [Running the app](../operations/running.md).

| Key | Default (`config.json`) | Meaning |
|---|---|---|
| `host` | `"127.0.0.1"` | address both servers bind; anything but loopback needs `api_token` for the API, and the web UI refuses it |
| `api_port` | `8000` | the API's port |
| `web_port` | `8001` | the web UI's port |
| `allowed_hosts` | `["127.0.0.1", "localhost"]` | `Host` headers served; also the origins the web UI accepts forms from |
| `api_token` | `""` | bearer token the API requires when set; a secret, so set it in `secrets.json` or with `APP__SERVER__API_TOKEN` |

### `hub`

Where ActionHub finds the onboarded repositories: see [Task contract](task-contract.md#how-actionhub-reads-the-repositories).

| Key | Default (`config.json`) | Meaning |
|---|---|---|
| `contract_dir` | `"contract"` | the folder with `repos.json`, the schemas and `validate.py`; relative to the project folder (the config folder's parent), or absolute |

### `alerts`

Messages to Discord or Slack when a run fails for good: see [Alerts](../operations/alerts.md).

| Key | Default (`config.json`) | Meaning |
|---|---|---|
| `discord.enabled`, `slack.enabled` | `false` | send alerts to that service; needs its `webhook_url` |
| `discord.webhook_url` | `""` | `https://discord.com/api/webhooks/<id>/<token>` (also on `discordapp.com`, `ptb.` or `canary.discord.com`); a secret: `secrets.json` or `APP__ALERTS__DISCORD__WEBHOOK_URL` only |
| `slack.webhook_url` | `""` | `https://hooks.slack.com/services/<team>/<app>/<token>`; a secret: `secrets.json` or `APP__ALERTS__SLACK__WEBHOOK_URL` only |
| `on_success` | `false` | also send one for each run that succeeds |
| `error_excerpt` | `false` | include up to 700 characters of the run's error. It can quote what your task printed, and it's sent to the service |
| `base_url` | `""` | the web UI's address, for a link to the run's page; empty: no link |

## Adding a setting

1. Add the field to its section in `src/project_action_hub/core/config/models.py` (no default).
2. Add the key and its value to `configs/config.json`, and to an environment file if it differs there.
3. Add it to the table above and bump this page's `last_updated`.
