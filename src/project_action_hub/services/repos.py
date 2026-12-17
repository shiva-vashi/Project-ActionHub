"""RepoCatalog: the onboarded repositories ActionHub reads tasks from, and each one's task manifest.

The contract folder (hub.contract_dir) holds repos.json, the schemas and validate.py. The catalog reads repos.json,
then each repository's task-manifest.json, and checks both with the contract's own validate.py, so ActionHub accepts
exactly what the repositories' contract tests accept.

One broken repository doesn't hide the others: its Repo carries the problems instead of tasks. A broken repos.json
or a missing validate.py fails the whole load with RepoCatalogError.

reload() reads everything again and swaps the result in at once, so readers on other threads see either the old
catalog or the new one, never half of each.
"""

import importlib.util
import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from project_action_hub.core.clock import Clock, SystemClock
from project_action_hub.core.exceptions import RepoCatalogError, RepoNotFoundError, UnknownTaskError

REPOS_FILE = "repos.json"
VALIDATOR_FILE = "validate.py"
VALIDATOR_MODULE = "actionhub_contract_validate"


@dataclass(frozen=True)
class RepoTask:
    """One task from a repository's manifest. `inputs` is the manifest's JSON Schema object for the task's inputs."""

    name: str
    description: str
    category: str | None
    inputs: Mapping[str, Any]
    exclusive: bool
    supports_dry_run: bool
    prints_only: bool

    @property
    def required(self) -> tuple[str, ...]:
        return tuple(self.inputs.get("required", ()))

    @property
    def rules(self) -> tuple[str, ...]:
        """Rules between inputs that the schema can't express, as sentences (inputs.x-rules)."""
        return tuple(self.inputs.get("x-rules", ()))


@dataclass(frozen=True)
class Repo:
    """An onboarded repository. When `problems` isn't empty, its manifest couldn't be used: `manifest` is None and
    `tasks` is empty."""

    name: str
    path: Path
    manifest_path: Path
    onboarded: str
    description: str
    manifest: Mapping[str, Any] | None
    tasks: tuple[RepoTask, ...]
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems

    def task(self, name: str) -> RepoTask:
        """The task `name`. Raises UnknownTaskError when the repository has none by that name."""
        for task in self.tasks:
            if task.name == name:
                return task
        raise UnknownTaskError(f"{self.name} has no task {name!r}")


@dataclass(frozen=True)
class CatalogSnapshot:
    repos: tuple[Repo, ...]
    loaded_at: datetime


class RepoCatalog:
    def __init__(self, contract_dir: Path, *, clock: Clock | None = None) -> None:
        self.contract_dir = contract_dir
        self._clock = clock or SystemClock()
        self._lock = threading.Lock()
        self._snapshot: CatalogSnapshot | None = None
        self._validator: ModuleType | None = None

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
        catalog, when repos.json or the validator is broken."""
        with self._lock:
            validator = self._load_validator()
            entries = self._read_repos(validator)
            snapshot = CatalogSnapshot(
                repos=tuple(_load_repo(entry, validator) for entry in entries),
                loaded_at=self._clock.now(),
            )
            self._snapshot = snapshot
            return snapshot

    def _load_validator(self) -> ModuleType:
        """The contract's validate.py, imported from the contract folder once."""
        if self._validator is not None:
            return self._validator
        path = self.contract_dir / VALIDATOR_FILE
        spec = importlib.util.spec_from_file_location(VALIDATOR_MODULE, path)
        if spec is None or spec.loader is None or not path.is_file():
            raise RepoCatalogError(f"The contract validator {path} is missing (hub.contract_dir)")
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            raise RepoCatalogError(f"The contract validator {path} can't be loaded: {exc}") from exc
        self._validator = module
        return module

    def _read_repos(self, validator: ModuleType) -> list[Mapping[str, Any]]:
        path = self.contract_dir / REPOS_FILE
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RepoCatalogError(f"{path} can't be read: {exc}") from exc
        problems: list[str] = validator.repos_problems(document)
        if problems:
            raise RepoCatalogError(f"{path} breaks the contract: {'; '.join(problems)}")
        entries: list[Mapping[str, Any]] = document["repos"]
        return entries


def _load_repo(entry: Mapping[str, Any], validator: ModuleType) -> Repo:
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
    problems: list[str] = validator.manifest_problems(manifest)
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
    )
