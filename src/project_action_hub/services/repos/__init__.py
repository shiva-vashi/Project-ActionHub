"""The onboarded repositories ActionHub reads tasks from, and each one's task manifest.

The contract folder (hub.contract_dir) holds repos.json, the schemas and validate.py. The catalog reads repos.json,
then each repository's task-manifest.json, and checks both with the contract's own validate.py, so ActionHub accepts
exactly what the repositories' contract tests accept.

One broken repository doesn't hide the others: its Repo carries the problems instead of tasks. A broken repos.json
or a missing validate.py fails the whole load with RepoCatalogError. So does a name that can't be one segment of a
URL path: ActionHub's web pages and API address a repository as /repos/<name>, and no escaping gets "/" through their
routing, or "." and ".." past a browser's path clean-up.

reload() reads everything again and swaps the result in at once, so readers on other threads see either the old
catalog or the new one, never half of each. With a snapshot folder, it also writes each usable repository's manifest
there (<repo>.json), so a run's own process uses the copy the catalog checked, not whatever the repository holds by
then; a repository that is no longer usable or listed loses its copy.

This package's names are what the rest of the app uses; behind it is a module per job: contract (validate.py), models
(a repository and its tasks), snapshots (the manifest copies) and catalog (RepoCatalog).
"""

from project_action_hub.services.repos.catalog import CatalogSnapshot, RepoCatalog, is_routable_name
from project_action_hub.services.repos.contract import ContractValidator, load_validator
from project_action_hub.services.repos.models import Repo, RepoTask, RetryRule
from project_action_hub.services.repos.snapshots import (
    ManifestSnapshot,
    read_snapshot,
    safe_file_name,
    snapshot_file,
    write_snapshots,
)

__all__ = [
    "CatalogSnapshot",
    "ContractValidator",
    "ManifestSnapshot",
    "Repo",
    "RepoCatalog",
    "RepoTask",
    "RetryRule",
    "is_routable_name",
    "load_validator",
    "read_snapshot",
    "safe_file_name",
    "snapshot_file",
    "write_snapshots",
]
