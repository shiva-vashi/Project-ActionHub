"""Builders for a task-contract folder and onboarded repositories in tests.

The contract folder gets copies of the official schemas and validate.py from this repository's contract/ folder, so
the tests check manifests exactly as ActionHub does.
"""

import copy
import json
import shutil
from pathlib import Path
from typing import Any

OFFICIAL_CONTRACT = Path(__file__).resolve().parents[2] / "contract"
CONTRACT_FILES = ("validate.py", "task-manifest.schema.json", "progress-event.schema.json", "repos.schema.json")

# A valid manifest: one task with a required and an optional input, a category, a rule and a dry run.
MANIFEST: dict[str, Any] = {
    "schema_version": "1",
    "app": {"name": "Video-Maker", "description": "Makes and uploads videos."},
    "invoke": {"command": ["uv", "run", "python", "main.py"], "dry_run_args": ["--dry-run"]},
    "tasks": [
        {
            "name": "create-playlist",
            "description": "Create a playlist and its gallery folder",
            "category": "publishing",
            "argv": ["--create-playlist", "{name}"],
            "inputs": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string", "description": "The playlist's name"},
                    "tone": {"type": "string", "description": "The playlist's tone", "x-cli": {"flag": "--tone"}},
                },
                "x-rules": ["tone needs name"],
            },
            "exclusive": True,
            "supports_dry_run": True,
        },
        {
            "name": "status",
            "description": "Show the last runs",
            "argv": ["--status"],
            "inputs": {"type": "object", "properties": {}},
            "prints_only": True,
        },
    ],
}


def manifest(name: str = "Video-Maker") -> dict[str, Any]:
    """A valid manifest for the app `name`."""
    document = copy.deepcopy(MANIFEST)
    document["app"]["name"] = name
    return document


def write_contract_dir(folder: Path, repos: list[dict[str, Any]] | None = None) -> Path:
    """`folder` with the official contract files and a repos.json listing `repos`. Returns the folder."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in CONTRACT_FILES:
        shutil.copyfile(OFFICIAL_CONTRACT / name, folder / name)
    write_repos(folder, repos or [])
    return folder


def write_repos(contract_dir: Path, repos: list[dict[str, Any]]) -> None:
    document = {"schema_version": "1", "repos": repos}
    (contract_dir / "repos.json").write_text(json.dumps(document), encoding="utf-8")


def repo_entry(path: Path, name: str = "Video-Maker", manifest_file: str = "task-manifest.json") -> dict[str, Any]:
    """A repos.json entry for the repository at `path`."""
    return {
        "name": name,
        "path": path.as_posix(),
        "manifest": manifest_file,
        "generate": ["uv", "run", "python", "main.py", "--write-task-manifest"],
        "test": ["uv", "run", "pytest"],
        "onboarded": "2026-12-17",
    }


def write_repo(folder: Path, document: object, manifest_file: str = "task-manifest.json") -> Path:
    """A repository folder with `document` as its manifest (str for raw text). Returns the folder."""
    folder.mkdir(parents=True, exist_ok=True)
    text = document if isinstance(document, str) else json.dumps(document)
    (folder / manifest_file).write_text(text, encoding="utf-8")
    return folder
