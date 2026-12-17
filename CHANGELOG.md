# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Project created from the `shiva-vashi/python-repo-template` template.
- Task contract version 1 in `contract/`: the task manifest and progress event schemas, `validate.py`, and the
  onboarding list `repos.json` ([Task contract](docs/reference/task-contract.md)).
- ActionHub reads its onboarded repositories: `contract/repos.json` and each repository's `task-manifest.json`, checked
  with the contract's own `validate.py`. A repository whose manifest can't be used shows its problems instead of
  tasks ([Task contract](docs/reference/task-contract.md#how-actionhub-reads-the-repositories)).
- Console command `repos [--json]`: lists the onboarded repositories and their tasks, and exits 1 when a manifest
  can't be used ([Running the app](docs/operations/running.md#console)).
- Setting `hub.contract_dir`: the folder holding the task contract, default `contract`
  ([Configuration](docs/reference/configuration.md#hub)).
- Dependency `jsonschema`, which the contract's `validate.py` needs.
