"""RepoCatalog: reads repos.json and every repository's manifest, checks them, and holds the result."""

import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from project_action_hub.core.clock import Clock, SystemClock
from project_action_hub.core.exceptions import RepoCatalogError, RepoNotFoundError
from project_action_hub.services.repos.contract import ContractValidator, load_validator
from project_action_hub.services.repos.models import Repo, RepoTask, RetryRule
from project_action_hub.services.repos.snapshots import write_snapshots

REPOS_FILE = "repos.json"
DOT_SEGMENTS = (".", "..")


@dataclass(frozen=True)
class CatalogSnapshot:
    repos: tuple[Repo, ...]
    loaded_at: datetime


def is_routable_name(name: str) -> bool:
    """Whether `name` can be one segment of a URL path once escaped: no "/", and not "." or ".."."""
    return "/" not in name and name not in DOT_SEGMENTS


class RepoCatalog:
    def __init__(self, contract_dir: Path, *, clock: Clock | None = None, snapshot_dir: Path | None = None) -> None:
        self.contract_dir = contract_dir
        self.snapshot_dir = snapshot_dir
        self._clock = clock or SystemClock()
        self._lock = threading.Lock()
        self._snapshot: CatalogSnapshot | None = None
        self._validator: ContractValidator | None = None

    def repos(self) -> tuple[Repo, ...]:
        """Every onboarded repository, in repos.json order. Loads the catalog on first use."""
        return self.snapshot().repos

    def get(self, name: str) -> Repo:
        """The repository `name`. Raises RepoNotFoundError when none is onboarded under that name."""
        for repo in self.repos():
            if repo.name == name:
                return repo
        raise RepoNotFoundError(f"No onboarded repository {name!r}")

    def snapshot(self) -> CatalogSnapshot:
        """The catalog as last loaded, loading it now if it never was."""
        snapshot = self._snapshot
        return snapshot if snapshot is not None else self.reload()

    def reload(self) -> CatalogSnapshot:
        """Read repos.json and every repository's manifest again. Raises RepoCatalogError, keeping the previous
        catalog, when repos.json or the validator is broken, or the manifest copies can't be written."""
        with self._lock:
            validator = self.validator()
            entries = self._read_repos(validator)
            snapshot = CatalogSnapshot(
                repos=tuple(_load_repo(entry, validator) for entry in entries),
                loaded_at=self._clock.now(),
            )
            if self.snapshot_dir is not None:
                try:
                    write_snapshots(self.snapshot_dir, snapshot.repos, snapshot.loaded_at)
                except OSError as exc:
                    raise RepoCatalogError(
                        f"The manifest copies in {self.snapshot_dir} can't be written: {exc}"
                    ) from exc
            self._snapshot = snapshot
            return snapshot

    def validator(self) -> ContractValidator:
        """The contract's validate.py, imported from the contract folder once."""
        if self._validator is None:
            self._validator = load_validator(self.contract_dir)
        return self._validator

    def _read_repos(self, validator: ContractValidator) -> list[Mapping[str, Any]]:
        path = self.contract_dir / REPOS_FILE
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RepoCatalogError(f"{path} can't be read: {exc}") from exc
        problems = validator.repos_problems(document)
        if problems:
            raise RepoCatalogError(f"{path} breaks the contract: {'; '.join(problems)}")
        entries: list[Mapping[str, Any]] = document["repos"]
        unusable = [entry["name"] for entry in entries if not is_routable_name(entry["name"])]
        if unusable:
            raise RepoCatalogError(
                f"{path} names a repository in a way its web pages can't address: "
                f"{', '.join(repr(name) for name in unusable)} (a name has no '/' and isn't '.' or '..')"
            )
        return entries


def _load_repo(entry: Mapping[str, Any], validator: ContractValidator) -> Repo:
    """One repository from its repos.json entry. Every reason its manifest can't be used goes in `problems`."""
    root = Path(entry["path"])
    manifest_path = root / entry["manifest"]

    def broken(*problems: str) -> Repo:
        return Repo(
            name=entry["name"],
            path=root,
            manifest_path=manifest_path,
            onboarded=entry["onboarded"],
            description="",
            manifest=None,
            tasks=(),
            problems=problems,
        )

    if not root.is_absolute():
        return broken(f"path {entry['path']!r} isn't absolute")
    if not manifest_path.resolve().is_relative_to(root.resolve()):
        return broken(f"manifest {entry['manifest']!r} is outside the repository")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return broken(f"{manifest_path} doesn't exist")
    except (OSError, ValueError) as exc:
        return broken(f"{manifest_path} can't be read: {exc}")
    problems = validator.manifest_problems(manifest)
    if not problems and manifest["app"]["name"] != entry["name"]:
        problems.append(f"app.name is {manifest['app']['name']!r}, but repos.json names it {entry['name']!r}")
    if problems:
        return broken(*problems)
    return Repo(
        name=entry["name"],
        path=root,
        manifest_path=manifest_path,
        onboarded=entry["onboarded"],
        description=manifest["app"]["description"],
        manifest=manifest,
        tasks=tuple(_task(task) for task in manifest["tasks"]),
        problems=(),
    )


def _task(task: Mapping[str, Any]) -> RepoTask:
    return RepoTask(
        name=task["name"],
        description=task["description"],
        category=task.get("category"),
        inputs=task["inputs"],
        exclusive=bool(task.get("exclusive", False)),
        supports_dry_run=bool(task.get("supports_dry_run", False)),
        prints_only=bool(task.get("prints_only", False)),
        timeout_seconds=task.get("timeout_seconds"),
        retry=RetryRule.of(task),
    )
