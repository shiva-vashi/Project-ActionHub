"""Checks for the ActionHub task contract, and how ActionHub turns a task and its inputs into a command line.

Each onboarded repository keeps a copy of this file next to the schemas (contract/actionhub/) and calls it from its
contract tests. Needs the jsonschema package.

    python validate.py manifest task-manifest.json
    python validate.py events run-events.jsonl
    python validate.py repos repos.json

Exits 0 when the file follows the contract, else prints one problem per line and exits 1.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
MANIFEST_SCHEMA = HERE / "task-manifest.schema.json"
EVENT_SCHEMA = HERE / "progress-event.schema.json"
REPOS_SCHEMA = HERE / "repos.schema.json"

INPUTS_JSON = "{inputs_json}"
PLACEHOLDER = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)(\?)?\}$")


class ContractError(ValueError):
    """A task or its inputs can't be turned into a command line."""


def _load_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _schema_problems(document: Any, schema_path: Path, where: str = "") -> list[str]:
    validator = Draft202012Validator(_load_json(schema_path), format_checker=FormatChecker())
    problems = []
    for error in sorted(validator.iter_errors(document), key=lambda e: list(e.absolute_path)):
        location = "/".join(str(p) for p in error.absolute_path) or "(root)"
        problems.append(f"{where}{location}: {error.message}")
    return problems


def manifest_problems(manifest: Any) -> list[str]:
    """Everything in `manifest` that breaks the contract: the schema first, then the rules it can't express."""
    problems = _schema_problems(manifest, MANIFEST_SCHEMA)
    if problems:
        return problems
    seen: set[str] = set()
    for task in manifest["tasks"]:
        name = task["name"]
        if name in seen:
            problems.append(f"tasks/{name}: the name is used twice")
        seen.add(name)
        problems.extend(f"tasks/{name}: {p}" for p in _task_problems(task, manifest["invoke"]))
    return problems


def _task_problems(task: Mapping[str, Any], invoke: Mapping[str, Any]) -> list[str]:
    inputs = task["inputs"]["properties"]
    required = set(task["inputs"].get("required", []))
    problems = [f"required names {r!r}, which isn't an input" for r in sorted(required - set(inputs))]
    argv_problems, placed, takes_json = _argv_problems(task["argv"], inputs, required)
    problems.extend(argv_problems)
    for input_name, spec in inputs.items():
        problems.extend(f"input {input_name!r}{p}" for p in _input_problems(spec, input_name in placed, takes_json))
    if task.get("supports_dry_run") and not invoke.get("dry_run_args"):
        problems.append("supports_dry_run is true, but invoke.dry_run_args is empty")
    if task.get("prints_only") and task.get("exclusive"):
        problems.append("a prints_only task can't be exclusive")
    retry = task.get("retry", {})
    if "max_attempts" in retry and not retry["safe"]:
        problems.append("retry.max_attempts is given, but retry.safe is false")
    return problems


def _argv_problems(
    argv: Sequence[str], inputs: Mapping[str, Any], required: set[str]
) -> tuple[list[str], set[str], bool]:
    """The problems of a task's argv, the inputs its placeholders place, and whether it takes {inputs_json}."""
    problems: list[str] = []
    placed: set[str] = set()
    takes_json = False
    for arg in argv:
        if arg == INPUTS_JSON:
            takes_json = True
            continue
        match = PLACEHOLDER.match(arg)
        if not match:
            if "{" in arg or "}" in arg:
                problems.append(f"argv {arg!r} isn't a placeholder: use a whole {{name}}, {{name?}} or {INPUTS_JSON}")
            continue
        input_name, optional = match.group(1), bool(match.group(2))
        if input_name not in inputs:
            problems.append(f"argv {arg!r} names no input")
        elif not optional and input_name not in required:
            problems.append(f"argv {arg!r} places an optional input: use {{{input_name}?}}, or make it required")
        placed.add(input_name)
    return problems, placed, takes_json


def _input_problems(spec: Mapping[str, Any], placed: bool, takes_json: bool) -> list[str]:
    """The problems of one input, each starting with the text that follows the input's name."""
    cli = spec.get("x-cli")
    if placed and cli:
        return [" is placed by argv and also has x-cli"]
    if not placed and not cli and not takes_json:
        return [" has no place on the command line: add x-cli or an argv placeholder"]
    kind = cli.get("kind", "value") if cli else None
    if kind == "switch" and spec["type"] != "boolean":
        return [": an x-cli switch must be a boolean"]
    if kind == "list" and spec["type"] != "array":
        return [": an x-cli list must be an array"]
    return []


def event_problems(lines: Sequence[str]) -> list[str]:
    """Every line of an events file that isn't a valid progress event."""
    problems = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError as e:
            problems.append(f"line {number}: not JSON ({e})")
            continue
        problems.extend(_schema_problems(event, EVENT_SCHEMA, where=f"line {number}: "))
    return problems


def repos_problems(repos: Any) -> list[str]:
    """Everything in repos.json that breaks its schema, and names used twice."""
    problems = _schema_problems(repos, REPOS_SCHEMA)
    if not problems:
        names = [r["name"] for r in repos["repos"]]
        problems.extend(f"repos: {n!r} is listed twice" for n in sorted({n for n in names if names.count(n) > 1}))
    return problems


def build_argv(
    manifest: Mapping[str, Any], task_name: str, inputs: Mapping[str, Any], *, dry_run: bool = False
) -> list[str]:
    """The command line ActionHub runs for `task_name` with `inputs`: invoke.command, the task's argv with its
    placeholders filled in, every other given input by its x-cli flag, then invoke.dry_run_args for a dry run.
    Raises ContractError for an unknown task or input, or a missing required one."""
    task = _checked_task(manifest, task_name, inputs, dry_run=dry_run)
    argv = list(manifest["invoke"]["command"])
    placed: set[str] = set()
    for arg in task["argv"]:
        if arg == INPUTS_JSON:
            argv.append(json.dumps({k: v for k, v in inputs.items() if v is not None}))
            placed.update(inputs)
            continue
        match = PLACEHOLDER.match(arg)
        if not match:
            argv.append(arg)
            continue
        placed.add(match.group(1))
        if inputs.get(match.group(1)) is not None:
            argv.append(_text(inputs[match.group(1)]))
    specs = task["inputs"]["properties"]
    for name, value in inputs.items():
        if name not in placed and value is not None:
            argv.extend(_cli_args(specs[name]["x-cli"], value))
    if dry_run:
        argv.extend(manifest["invoke"].get("dry_run_args", []))
    return argv


def _checked_task(
    manifest: Mapping[str, Any], task_name: str, inputs: Mapping[str, Any], *, dry_run: bool
) -> Mapping[str, Any]:
    """The task `task_name`, once its inputs and dry run are known to fit it."""
    task: Mapping[str, Any] | None = next((t for t in manifest["tasks"] if t["name"] == task_name), None)
    if task is None:
        raise ContractError(f"No task {task_name!r}")
    unknown = sorted(set(inputs) - set(task["inputs"]["properties"]))
    if unknown:
        raise ContractError(f"{task_name} takes no input {', '.join(unknown)}")
    missing = [r for r in task["inputs"].get("required", []) if inputs.get(r) is None]
    if missing:
        raise ContractError(f"{task_name} needs {', '.join(missing)}")
    if dry_run and not task.get("supports_dry_run"):
        raise ContractError(f"{task_name} has no dry run")
    return task


def _cli_args(cli: Mapping[str, Any], value: Any) -> list[str]:
    """One input on the command line, by its x-cli flag and kind."""
    kind = cli.get("kind", "value")
    if kind == "switch":
        return [cli["flag"]] if value else []
    if kind == "list":
        return [cli["flag"], *(_text(v) for v in value)]
    return [cli["flag"], _text(value)]


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in ("manifest", "events", "repos"):  # noqa: PLR2004 - kind and path
        sys.stderr.write("usage: validate.py manifest|events|repos <file>\n")
        return 2
    kind, path = args[0], Path(args[1])
    if kind == "events":
        problems = event_problems(path.read_text(encoding="utf-8").splitlines())
    elif kind == "repos":
        problems = repos_problems(_load_json(path))
    else:
        problems = manifest_problems(_load_json(path))
    sys.stdout.writelines(f"{problem}\n" for problem in problems)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
