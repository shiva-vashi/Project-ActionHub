"""The copies of the usable repositories' manifests, <repo>.json each: the catalog writes them on every load, and a
run's own process reads its repository's."""

import hashlib
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from project_action_hub.core.clock import to_iso
from project_action_hub.core.exceptions import RepoCatalogError, RepoNotFoundError
from project_action_hub.services.repos.models import Repo

SNAPSHOT_SUFFIX = ".json"
UNSAFE_FILE_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]")


@dataclass(frozen=True)
class ManifestSnapshot:
    """The copy of a usable repository's manifest written on the catalog's last load."""

    name: str
    path: Path
    manifest: Mapping[str, Any]
    taken_at: str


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
