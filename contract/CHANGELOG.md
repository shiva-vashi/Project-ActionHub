# Task contract changelog

Every version of the ActionHub task contract. [docs/reference/task-contract.md](../docs/reference/task-contract.md)
describes the current one.

## Version 1 (2026-12-17)

- The task manifest: an app's tasks, their inputs, and how to run them through its command line.
- Progress events: `ACTIONHUB_RUN_ID`, `ACTIONHUB_EVENTS_FILE`, and the events a run appends to that file.
- `repos.json`: the repositories ActionHub reads tasks from.
- `validate.py`: checks all three, and builds a task's command line.
