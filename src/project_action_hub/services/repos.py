"""RepoCatalog: the onboarded repositories ActionHub reads tasks from, and each one's task manifest.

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
"""

import hashlib
import importlib.util
import json
import os
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from project_action_hub.core.clock import Clock, SystemClock, to_iso
from project_action_hub.core.exceptions import RepoCatalogError, RepoNotFoundError, UnknownTaskError
from project_action_hub.core.tasking import InvalidRequestError

REPOS_FILE = "repos.json"
VALIDATOR_FILE = "validate.py"
VALIDATOR_MODULE = "actionhub_contract_validate"
SNAPSHOT_SUFFIX = ".json"
UNSAFE_FILE_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]")
DOT_SEGMENTS = (".", "..")


class ContractValidator:
    """The contract's validate.py, with types: its checks, and how it builds a task's command line."""

    def __init__(self, module: ModuleType) -> None:
        self._module = module

    def repos_problems(self, document: object) -> list[str]:
        problems: list[str] = self._module.repos_problems(document)
        return problems

    def manifest_problems(self, manifest: object) -> list[str]:
        problems: list[str] = self._module.manifest_problems(manifest)
        return problems

    def event_problems(self, lines: Sequence[str]) -> list[str]:
        problems: list[str] = self._module.event_problems(lines)
        return problems

    def input_problems(self, schema: Mapping[str, Any], inputs: Mapping[str, Any]) -> list[str]:
        """Every way `inputs` break a task's inputs schema (types, enums, ranges), one line each. Uses the
        jsonschema package the contract's validate.py imports."""
        validator = self._module.Draft202012Validator(dict(schema), format_checker=self._module.FormatChecker())
        problems = []
        for error in sorted(validator.iter_errors(dict(inputs)), key=lambda e: list(e.absolute_path)):
            location = "/".join(str(p) for p in error.absolute_path)
            problems.append(f"{location}: {error.message}" if location else str(error.message))
        return problems

    def build_argv(
        self, manifest: Mapping[str, Any], task: str, inputs: Mapping[str, Any], *, dry_run: bool
    ) -> list[str]:
        """The command line for `task` with `inputs`. Raises InvalidRequestError when they don't fit the task."""
        try:
            argv: list[str] = self._module.build_argv(manifest, task, inputs, dry_run=dry_run)
        except self._module.ContractError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return argv


def load_validator(contract_dir: Path) -> ContractValidator:
    """Import the contract's validate.py from `contract_dir`. Raises RepoCatalogError when it's missing or broken."""
    path = contract_dir / VALIDATOR_FILE
    spec = importlib.util.spec_from_file_location(VALIDATOR_MODULE, path)
    if spec is None or spec.loader is None or not path.is_file():
        raise RepoCatalogError(f"The contract validator {path} is missing (hub.contract_dir)")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise RepoCatalogError(f"The contract validator {path} can't be loaded: {exc}") from exc
    return ContractValidator(module)


@dataclass(frozen=True)
class RetryRule:
    """A task's retry declaration: whether ActionHub may run it again by itself after its command has run and failed.
    `max_attempts` None: tasks.max_attempts applies."""

    safe: bool = False
    max_attempts: int | None = None

    @classmethod
    def of(cls, task: Mapping[str, Any]) -> RetryRule:
        """The rule of a manifest's task. One that declares none isn't safe to run again."""
        retry = task.get("retry", {})
        return cls(safe=bool(retry.get("safe", False)), max_attempts=retry.get("max_attempts"))

    def allows(self, attempt: int) -> bool:
        """Whether attempt number `attempt` may start after an earlier attempt's command ran and failed."""
        return self.safe and (self.max_attempts is None or attempt <= self.max_attempts)


@dataclass(frozen=True)
class RepoTask:
    """One task from a repository's manifest. `inputs` is the manifest's JSON Schema object for the task's inputs;
    `timeout_seconds` is None when the task declares none, so tasks.timeout_seconds applies."""

    name: str
    description: str
    category: str | None
    inputs: Mapping[str, Any]
    exclusive: bool
    supports_dry_run: bool
    prints_only: bool
    timeout_seconds: float | None = None
    retry: RetryRule = RetryRule()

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


@dataclass(frozen=True)
class ManifestSnapshot:
    """The copy of a usable repository's manifest written on the catalog's last load."""

    name: str
    path: Path
    manifest: Mapping[str, Any]
    taken_at: str


def is_routable_name(name: str) -> bool:
    """Whether `name` can be one segment of a URL path once escaped: no "/", and not "." or ".."."""
    return "/" not in name and name not in DOT_SEGMENTS


def safe_file_name(name: str) -> str:
    """A repository's name as a file name: unchanged when it's safe, else made safe and told apart by a hash."""
    safe = UNSAFE_FILE_CHARACTERS.sub("_", name)
    if safe != name:
        safe += "-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return safe


def snapshot_file(folder: Path, name: str) -> Path:
    """Where the manifest copy of the repository `name` lives."""
    return folder / f"{safe_file_name(name)}{SNAPSHOT_SUFFIX}"


def write_snapshots(folder: Path, repos: Sequence[Repo], taken_at: datetime) -> None:
    """Write the manifest of every usable repository to `folder`, and remove every other copy there."""
    folder.mkdir(parents=True, exist_ok=True)
    kept: set[Path] = set()
    for repo in repos:
        if repo.manifest is None:
            continue
        target = snapshot_file(folder, repo.name)
        document = {"name": repo.name, "path": str(repo.path), "manifest": repo.manifest, "taken_at": to_iso(taken_at)}
        temporary = target.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(document, indent=2), encoding="utf-8")
        temporary.replace(target)
        kept.add(target)
    for stale in folder.glob(f"*{SNAPSHOT_SUFFIX}"):
        if stale not in kept:
            stale.unlink(missing_ok=True)


def read_snapshot(folder: Path, name: str) -> ManifestSnapshot:
    """The manifest copy of the repository `name`. Raises RepoNotFoundError when there's none: the repository isn't
    onboarded, or its manifest couldn't be used on the catalog's last load."""
    path = snapshot_file(folder, name)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RepoNotFoundError(
            f"No usable manifest of {name!r} was saved ({path}); check `repos` and reload the catalog"
        ) from None
    except (OSError, ValueError) as exc:
        raise RepoCatalogError(f"The manifest copy {path} can't be read: {exc}") from exc
    return ManifestSnapshot(
        name=document["name"], path=Path(document["path"]), manifest=document["manifest"], taken_at=document["taken_at"]
    )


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
