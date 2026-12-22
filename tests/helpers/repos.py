"""Builders for a task-contract folder and onboarded repositories in tests.

The contract folder gets copies of the official schemas and validate.py from this repository's contract/ folder, so
the tests check manifests exactly as ActionHub does.
"""

import copy
import json
import shutil
import sys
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


# A tiny repository whose command line is a Python script, for running tasks for real. It writes progress events
# to ACTIONHUB_EVENTS_FILE when that's set, prints to standard output and error, sleeps, and exits with a given code.
# With --busy-once, its first run reports one item and exits busy (3), leaving busy.marker in the repository.
TOOL_SCRIPT = """
import argparse, json, os, sys, time

parser = argparse.ArgumentParser()
parser.add_argument("action")
parser.add_argument("count", nargs="?", type=int, default=0)
parser.add_argument("--code", type=int, default=0)
parser.add_argument("--sleep", type=float, default=0)
parser.add_argument("--bad-events", action="store_true")
parser.add_argument("--busy-once", action="store_true")
parser.add_argument("--dry-run", action="store_true")
args = parser.parse_args()
events = os.environ.get("ACTIONHUB_EVENTS_FILE")
run_id = os.environ.get("ACTIONHUB_RUN_ID", "")


def emit(event, **fields):
    if events:
        line = {"schema_version": "1", "time": "2026-12-17T06:00:00+05:30", "run_id": run_id, "event": event}
        with open(events, "a", encoding="utf-8") as file:
            file.write(json.dumps({**line, **fields}) + "\\n")


if args.action == "hello":
    print(f"hello from {os.getcwd()}; APP_ENV={os.environ.get('APP_ENV', '-')}")
    sys.exit(0)
emit("run.started")
if args.busy_once and not os.path.exists("busy.marker"):
    open("busy.marker", "w").close()
    emit("item.started", item={"id": "waiting", "name": "Waiting"})
    emit("log", message="busy: try again")
    sys.exit(3)
if args.bad_events and events:
    with open(events, "a", encoding="utf-8") as file:
        file.write("not json\\n")
    emit("log", message="from another run", run_id="another-run")
for number in range(args.count):
    item = {"id": f"item-{number}", "name": f"Item {number}"}
    emit("item.started", item=item)
    emit("item.finished", item={**item, "status": "succeeded"}, progress={"done": number + 1, "total": args.count})
emit("log", message=f"dry_run={args.dry_run}")
time.sleep(args.sleep)
if args.code:
    print("something broke", file=sys.stderr)
emit("run.finished", outcome="succeeded" if args.code == 0 else "failed")
sys.exit(args.code)
"""

TOOL_EXIT_CODES = {"0": "succeeded", "3": "busy", "4": "cancelled", "5": "invalid_input"}


def tool_manifest(name: str = "Tool-Repo") -> dict[str, Any]:
    """The manifest of the tool repository: `make` (exclusive, with a dry run) and `hello` (prints only)."""
    return {
        "schema_version": "1",
        "app": {"name": name, "description": "A tool for tests."},
        "invoke": {
            "command": [sys.executable, "tool.py"],
            "dry_run_args": ["--dry-run"],
            "exit_codes": dict(TOOL_EXIT_CODES),
        },
        "tasks": [
            {
                "name": "make",
                "description": "Make some items",
                "argv": ["make", "{count}"],
                "inputs": {
                    "type": "object",
                    "required": ["count"],
                    "properties": {
                        "count": {"type": "integer", "minimum": 0, "description": "How many items"},
                        "code": {"type": "integer", "description": "Exit code", "x-cli": {"flag": "--code"}},
                        "sleep": {"type": "number", "description": "Seconds to sleep", "x-cli": {"flag": "--sleep"}},
                        "bad_events": {
                            "type": "boolean",
                            "description": "Write broken event lines",
                            "x-cli": {"flag": "--bad-events", "kind": "switch"},
                        },
                        "busy_once": {
                            "type": "boolean",
                            "description": "Exit busy the first time",
                            "x-cli": {"flag": "--busy-once", "kind": "switch"},
                        },
                    },
                },
                "exclusive": True,
                "supports_dry_run": True,
            },
            {
                "name": "hello",
                "description": "Say hello",
                "argv": ["hello"],
                "inputs": {"type": "object", "properties": {}},
                "prints_only": True,
            },
        ],
    }


# A repository with one task that takes every type of input, two of them named like the run options of the web UI's
# form. Its script prints the inputs it was given.
INPUTS_SCRIPT = "import sys\nprint(sys.argv[1:])\n"
EVERY_INPUT: dict[str, Any] = {
    "name": {"type": "string", "description": "Any text"},
    "count": {"type": "integer", "description": "A whole number", "default": 3},
    "ratio": {"type": "number", "description": "Any number"},
    "tone": {"type": "string", "description": "One of a few words", "enum": ["calm", "bright"]},
    "scale": {"type": "number", "description": "One of a few numbers", "enum": [1, 2.5]},
    "overwrite": {"type": "boolean", "description": "Off unless ticked"},
    "upload": {"type": "boolean", "description": "On unless switched off", "default": True},
    "tags": {"type": "array", "description": "Some words", "items": {"type": "string"}},
    "sizes": {"type": "array", "description": "Some whole numbers", "items": {"type": "integer"}},
    "priority": {"type": "string", "description": "An input that shares a run option's name"},
    "dry_run": {"type": "boolean", "description": "Another one"},
}


def inputs_manifest(name: str = "Inputs-Repo") -> dict[str, Any]:
    """The manifest of a repository whose task `every` takes EVERY_INPUT; `name` is required."""
    return {
        "schema_version": "1",
        "app": {"name": name, "description": "Takes every type of input."},
        "invoke": {"command": [sys.executable, "inputs.py"], "dry_run_args": ["--dry-run"]},
        "tasks": [
            {
                "name": "every",
                "description": "Print the inputs",
                "argv": ["{inputs_json}"],
                "inputs": {"type": "object", "required": ["name"], "properties": copy.deepcopy(EVERY_INPUT)},
                "supports_dry_run": True,
            }
        ],
    }


def onboard_inputs_repo(project_dir: Path, name: str = "Inputs-Repo") -> Path:
    """The repository of inputs_manifest() in `project_dir`/repos, the only one onboarded. Returns its folder."""
    root = write_repo(project_dir / "repos" / name, inputs_manifest(name))
    (root / "inputs.py").write_text(INPUTS_SCRIPT, encoding="utf-8")
    write_contract_dir(project_dir / "contract", [repo_entry(root, name)])
    return root


def write_tool_repo(folder: Path, name: str = "Tool-Repo", **make_fields: object) -> Path:
    """The tool repository at `folder`: its manifest, with `make_fields` added to the task `make`, and tool.py.
    Returns the folder."""
    document = tool_manifest(name)
    document["tasks"][0].update(make_fields)
    write_repo(folder, document)
    (folder / "tool.py").write_text(TOOL_SCRIPT, encoding="utf-8")
    return folder


def onboard_tool_repo(project_dir: Path, name: str = "Tool-Repo", **make_fields: object) -> Path:
    """The tool repository in `project_dir`/repos, listed in `project_dir`/contract (hub.contract_dir's default), with
    `make_fields` added to its task `make`. Returns the repository's folder."""
    root = write_tool_repo(project_dir / "repos" / name, name, **make_fields)
    write_contract_dir(project_dir / "contract", [repo_entry(root, name)])
    return root
