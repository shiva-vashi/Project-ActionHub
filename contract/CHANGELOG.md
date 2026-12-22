# Task contract changelog

Every version of the ActionHub task contract. [docs/reference/task-contract.md](../docs/reference/task-contract.md)
describes the current one.

## Version 1, additions (2026-12-21)

Two optional task fields. Every existing manifest stays valid, so `schema_version` stays `"1"`.

- `timeout_seconds`: how long the task's command may run. Absent: ActionHub's `tasks.timeout_seconds`.
- `retry`: `{"safe": true, "max_attempts": 3}` says ActionHub may run the task again by itself after a timeout, failure
  or crash. Absent: it may not. Before, ActionHub retried every timed-out task.
- `validate.py` refuses `retry.max_attempts` when `retry.safe` is false.

A repository needs the updated contract copy (`actionhub-sync`) before its manifest can use them: the older schema
refuses unknown task fields.

## Version 1 (2026-12-17)

- The task manifest: an app's tasks, their inputs, and how to run them through its command line.
- Progress events: `ACTIONHUB_RUN_ID`, `ACTIONHUB_EVENTS_FILE`, and the events a run appends to that file.
- `repos.json`: the repositories ActionHub reads tasks from.
- `validate.py`: checks all three, and builds a task's command line.
