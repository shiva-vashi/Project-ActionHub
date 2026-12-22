---
title: Alerts
last_updated: 2026-12-21
---

# Alerts

[Docs](../INDEX.md) › Operations › Alerts

ActionHub can post a message to Discord, Slack or both when a run fails for good, so an unattended job doesn't fail
unnoticed. Alerts are off until you turn them on.

## Set up

### 1. Get a webhook URL

- **Discord:** in your server, **Server Settings** → **Integrations** → **Webhooks** → **New Webhook**, pick the channel,
  then **Copy Webhook URL**. It looks like `https://discord.com/api/webhooks/<id>/<token>`.
- **Slack:** create an app at [api.slack.com/apps](https://api.slack.com/apps), turn on **Incoming Webhooks**, then
  **Add New Webhook to Workspace** and pick the channel. It looks like
  `https://hooks.slack.com/services/<team>/<app>/<token>`.

Anyone who has the URL can post to the channel, so treat it like a password. If it gets out, delete the webhook there and
make a new one.

### 2. Save the URL

Put it in `configs/secrets.json`, which git ignores. If you have that file already, add the `alerts` part to it;
otherwise copy `configs/secrets.template.json` first. Leave out the service you don't use, or leave its URL empty.

```json
{
  "alerts": {
    "discord": { "webhook_url": "<your webhook URL>" }
  }
}
```

The variables `APP__ALERTS__DISCORD__WEBHOOK_URL` and `APP__ALERTS__SLACK__WEBHOOK_URL` work too. No other file may hold
the URL, `config.local.json` included.

### 3. Turn the service on

In `configs/config.local.json` (read in `dev` only; for `stage` or `prod`, use `configs/config.<env>.json`):

```json
{
  "alerts": {
    "discord": { "enabled": true }
  }
}
```

An enabled service whose URL is missing, or isn't one of that service's own `https` addresses, stops the app at startup.
The error names the setting and never shows the URL.

### 4. Send a test

```powershell
uv run python -m project_action_hub alerts test
```

It posts a test message to every enabled service at once, without a worker, and prints `discord: sent` or why it
failed. It exits `1` when one failed or none is enabled.

### 5. Restart ActionHub

Restart the worker, the web UI and the API: each reads its config when it starts, and any of them can be the one that
finds a dead run.

## What sends an alert

| A run | Alert |
|---|---|
| ends as `failed`, [abandoned runs](tasks.md#abandoned-runs-and-orphans) and dry runs included | yes |
| failed an attempt and will be retried | no; only if the last attempt fails too |
| was cancelled | no |
| succeeded | only with `alerts.on_success` |

## What it says

    Video-Maker create-playlist failed
    Status: failed (repo_failed)
    Started: 2026-12-21 06:00:00 UTC
    Duration: 2 h 13 min
    Run ID: run-20261221-060000-0a1b2c3d

- **Link:** set `alerts.base_url` to the web UI's address, such as `http://127.0.0.1:8001`, to add a link to the run's
  page. It opens only where that address can be reached.
- **Error text:** set `alerts.error_excerpt` to `true` to add up to 700 characters of the run's error. For a repository's
  task that quotes the end of what its command wrote to standard error, and it's sent to Discord or Slack. It's off by
  default because that text can hold file paths, names or secrets your task printed.
- The run's inputs are never sent.
- An alert can't mention anyone, whatever a task prints.

Every setting is in [Configuration](../reference/configuration.md#alerts).

## When it's sent

**The worker sends the alerts**, so none arrives while no worker is running. Recording a run's end also queues its alert
in the database, in one step, whether the run's process, a worker, the web UI, the API or the console records it. The
next worker finds the alert there, even if the process that queued it died right after.

- Keep a worker running if you schedule `--now` jobs in Task Scheduler: those runs need no worker, but their alerts do.
- A worker sends within a few seconds. It sends in the background, so a slow webhook doesn't hold up the runs.
- A try that fails (no answer within 10 seconds, or any answer but success) is repeated after 1, 4, 16, 64 and 256
  minutes. After 6 tries, about 5.7 hours, the alert is given up. Each service has its own tries.
- An alert more than a day old is dropped, so a worker started after a long break doesn't send a burst.
- Several workers can run at once: each alert is claimed by one of them. An alert can still arrive twice when the
  worker dies, or the service's answer is lost, just after the service took the message.
- A delivery problem never changes how the run ended.

## Troubleshooting

`alerts test` shows most problems. The worker's log has the rest, under these operations:

| Operation | Meaning |
|---|---|
| `alert.sent` | the service took the message |
| `alert.retry` | a try failed; it's repeated later |
| `alert.failed` | given up after the last try |
| `alert.dropped` | over a day old, or its last try was cut off when the worker died |
| `alert.send` | the queued alerts couldn't be read; the worker carries on |

| Message | What to check |
|---|---|
| `the service answered HTTP 401`, `403` or `404` | the webhook was deleted, or the URL is incomplete: make a new one |
| `the service answered HTTP 302` | something between ActionHub and the service redirects, such as a sign-in page of the network; redirects are never followed |
| `the service answered HTTP 429` | too many messages at once; the next try usually gets through |
| `the service couldn't be reached (...)` | the network, DNS or a proxy |
