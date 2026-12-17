# ActionHub task contract

The official copy of the contract every onboarded app follows: its task manifest and the progress events its runs
write. [docs/reference/task-contract.md](../docs/reference/task-contract.md) explains it, and
[CHANGELOG.md](CHANGELOG.md) lists its versions.

Onboarded repositories keep a copy of `task-manifest.schema.json`, `progress-event.schema.json` and `validate.py` in
their own `contract/actionhub/` folder. Change the files here, never the copies, then run the `actionhub-sync` skill.
