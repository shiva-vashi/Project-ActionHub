---
title: Logging
last_updated: 2026-12-17
---

# Logging

[Docs](../INDEX.md) › Operations › Logging

Every log line carries the request's **tracking ID**, so one request can be followed end to end: through the
interface that received it, the task run, each step, and the services it called.

## Where logs go

| Destination | Format | Level |
|---|---|---|
| Console (stderr) | text, or ECS JSON when `logging.console_format` is `json` | `logging.level` (a caller can raise it, e.g. to `WARNING` for scheduled runs) |
| `<logs_dir>/app.log` | text: `2026-12-12 10:00:00 INFO    [trk-…\|run-…] logger: message` | `logging.level` |
| `<logs_dir>/events.jsonl` | one ECS JSON document per line, for Filebeat → Elasticsearch | `logging.level` |

Both files rotate at midnight and keep `logging.retention_days` days.

## Per-run log files

A task run's own process writes its events to the run's files instead of the daily ones:

| File | Format |
|---|---|
| `<logs_dir>/runs/<run_id>.log` | text, as `app.log` |
| `<logs_dir>/runs/<run_id>.jsonl` | ECS JSON, as `events.jsonl` |

Only that process writes them and they never rotate, so no two processes rotate the same file (Windows can't
rename a file another process has open). The worker deletes run files older than `logging.retention_days`. Ship
`runs/*.jsonl` alongside `events.jsonl` to Elasticsearch.

## IDs on every event

| ECS field | Context field | Meaning |
|---|---|---|
| `trace.id` | `tracking_id` | one request, end to end. Taken from the caller (e.g. an `X-Request-ID` header) when it's 1–128 characters of letters, digits and `. _ : -`; otherwise a new `trk-<32 hex>` |
| `app.run_id` | `run_id` | one task run: `run-<UTC time>-<8 hex>` |
| `app.batch_id` | `batch_id` | a batch of items inside a run (optional) |
| `app.scope`, `app.task`, `app.step` | same | where in the app the event came from |

Other ECS fields: `event.dataset` (the category: `run`, `batch`, `item`, `step`, `method`, `http`, `state`,
`log`, `error`), `event.action` (the operation, e.g. `orders.download`), `event.outcome`, `event.duration`
(nanoseconds), `service.name` / `service.version` / `service.environment`, and `error.type` / `error.code` /
`error.message` / `error.stack_trace`. Up to 10 extra details go in `app.metadataKey1Name` / `app.metadataKey1Value`
… `app.metadataKey10Value`; `app.metadataDropped` counts any beyond 10.

## Error codes

`error.code` is stable, so dashboards can count failures and the task runner can decide whether to retry:

| Code | Retryable | From |
|---|---|---|
| `timeout` | yes | `TimeoutError` |
| `connection` | yes | `ConnectionError` |
| `rate_limited` | yes | HTTP 429 |
| `http_5xx` | yes | HTTP 500 and above |
| `auth` | no | HTTP 401, 403 |
| `not_found` | no | HTTP 404, `FileNotFoundError` |
| `http_4xx` | no | other HTTP 4xx |
| `config` | no | `ConfigError` |
| `validation` | no | pydantic `ValidationError` |
| `dependency_missing` | no | `ImportError` |
| `interrupted` | no | Ctrl+C |
| `repo_busy` | yes | a repository's command exited with a code its manifest maps to `busy` |
| `repo_failed`, `repo_crashed`, `repo_invalid_input` | no | a repository's command exited with a code its manifest maps to `failed`, `crashed` or `invalid_input` (an unlisted code is `failed`) |
| `repo_not_found` | no | a repository's program or working folder is missing |
| `unknown` | no | anything else |

A project adds its own codes with `CLASSIFIER.register(...)` (`project_action_hub.core.logging`); registered rules are
asked before the built-in ones. The `repo_*` codes come from `RepoRunError`, registered by `tasks.py`; see
[Task contract](../reference/task-contract.md#running-a-repository-task).

## Finding a request's logs

```powershell
Select-String -Path var\logs\app.log -Pattern "trk-0123abcd"
```

In Kibana: `trace.id : "trk-0123abcd"`, or `app.run_id : "run-…"` for one run.
