---
title: Schedules
last_updated: 2026-12-21
---

# Schedules

[Docs](../INDEX.md) › Operations › Schedules

A schedule has the [worker](running.md#worker) queue a run of a repository's task by itself: every hour, every day at a
time, or on chosen days of the week at a time. It holds the repository, the task, its inputs and whether it's a dry run.
ActionHub creates none by itself, and it never reads or changes Windows Task Scheduler jobs.

**A schedule only works while a worker runs.** Without one, nothing is queued, and the web UI and `schedules list` say so.
[`register-scheduled-task.ps1 -Worker`](running.md#scripts) starts a worker each time you log on.

## Creating a schedule

In the web UI, open the task under **Repositories**, choose **Schedule this task**, pick the times, fill in the inputs
and press **Create schedule**. From the console:

```powershell
uv run python -m project_action_hub schedules add "Pdf Extractor" my-task --every daily --at 06:30 -p limit=5
uv run python -m project_action_hub schedules add Project-Rudra my-task --every weekly --day mon --day thu --at 07:00
uv run python -m project_action_hub schedules add Project-Rudra my-task --every hourly --minute 15 --dry-run
```

The first run is at the next time that comes, never at once. A request that couldn't be queued now, for example with an
input missing, is refused.

If the task already has a job in Windows Task Scheduler, disable that job first: ActionHub doesn't know about it, so the
task would run twice.

## Managing schedules

The web UI, the console and the [API](#api) manage the same schedules by the same rules.

| Web UI | Console | Does |
|---|---|---|
| **Schedules** (`/schedules`) | `schedules list [--json]` | list them, with each one's next run, last run and its result, and any problem |
| **Schedule this task** on a task's page | `schedules add REPO TASK --every hourly\|daily\|weekly [--minute M] [--at HH:MM] [--day mon ...] [-p key=value ...] [--params JSON] [--dry-run] [--paused]` | create one |
| the form on a schedule's page (`/schedules/<id>`) | `schedules edit ID [the same time options] [-p key=value ...] [--params JSON] [--dry-run \| --no-dry-run]` | change its times, inputs or dry run |
| **Pause**, **Resume** | `schedules pause ID`, `schedules resume ID` | stop it from queueing runs, and start again |
| **Delete** | `schedules delete ID` | delete it; its runs stay |

- In the console, what you leave out of `edit` stays as it is. `-p` changes one input; `--params` replaces all of them.
- The repository and the task can't be changed: create another schedule instead.
- Pausing or deleting a schedule doesn't cancel a run it already queued.

A scheduled run goes through the same checks, lock key and retry rule as any other
([Repository tasks](tasks.md#repository-tasks)). Its source is `schedule:<id>`, which its page links to the schedule.
Each one has its own tracking ID.

## Times

Times are the computer's local time. Weekly days are `mon` to `sun`.

| When the clocks change | What happens that day |
|---|---|
| A daily or weekly time doesn't exist (02:30 when 02:00 becomes 03:00) | one run, as much later as the clocks moved: 03:30 |
| A daily or weekly time happens twice (01:30 when 02:00 becomes 01:00) | one run, the first time |
| Hourly | a run every real hour, so 23 or 25 that day |

After you change the computer's time zone, restart the worker, the web UI and the API. The next run then follows the
new zone.

## When a run isn't queued

A time that queues nothing is **skipped**, not put off: the schedule goes on to its next time. The schedule shows the
last skipped time and why, and the worker logs it as `schedule.skipped`.

| Skipped because | Rule |
|---|---|
| its previous run hasn't finished | while the schedule's last run is queued, running or waiting for a retry, no other is queued. Another schedule's runs don't count |
| the time was missed | see below |
| it can't be queued any more | the repository, the task or an input no longer fits, for example after a manifest change |

### Missed times

When no worker was running, or the computer was off or asleep, only the **latest** missed time counts:

- up to **1 hour** late, it's queued once;
- later than that, it's skipped.

So a worker that starts after days queues at most one run per schedule, and never a burst. An hourly schedule's latest
time is always less than an hour old, so it queues one run when the worker starts. The limit isn't a setting.

Creating, resuming or editing a schedule counts from that moment: the next run is at the first time after it. A time that
was due but not queued yet is dropped, so no change ever starts a run at once.

### Problems

A schedule that can't be queued shows a **problem** in the web UI, the console and the API, with the reason. It stays on,
queues nothing, and doesn't affect other schedules. Fix the manifest, or edit or delete the schedule. The web UI and the
API check against the repositories as they last read them, so press **Reload** on the **Repositories** page after a
manifest change. The worker reads the repositories again each time a run is due.

When `repos.json` itself can't be read, the due runs wait and the worker tries again every 30 seconds, until they're more
than an hour late.

## Exactly one run

The run is stored and the schedule moved on to its next time in one database transaction, and only if the schedule still
waits for the time the worker saw. So with several workers one of them queues the run, and a worker that dies meanwhile
leaves either both changes or neither: then the next pass queues it.

## API

| Call | Does |
|---|---|
| `GET /schedules` | every schedule |
| `POST /schedules` | create one: `{"repo", "task", "inputs", "dry_run", "timing", "enabled"}` → `201` and the schedule |
| `GET /schedules/{id}` | one schedule |
| `PATCH /schedules/{id}` | change any of `{"inputs", "dry_run", "timing", "enabled"}`; `"enabled": false` pauses it. `inputs` and `timing` replace the old ones as a whole |
| `DELETE /schedules/{id}` | delete it → `204` |

`timing` is one of:

```json
{"every": "hourly", "minute": 15}
{"every": "daily", "at": "06:30"}
{"every": "weekly", "days": ["mon", "thu"], "at": "06:30"}
```

A schedule also has `when` (its times in words), `next_run_at` (UTC, `null` while paused), `last_run_at`, `last_run_id`,
`last_run` (the run, or `null` when it was deleted after `tasks.history_keep_days`), `skipped` (`at`, `kind` and `reason`
of the last skipped time; `kind` is `previous_run`, `missed` or `invalid`) and `problem`, `""` when there's none. An
unknown schedule is `404`, and a request that doesn't fit is `422`.
