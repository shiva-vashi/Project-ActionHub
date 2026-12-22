"""Reading a task's inputs from --params and --param."""

import json
from collections.abc import Sequence
from typing import Any

import typer


def parse_params(params_json: str | None, pairs: Sequence[str]) -> dict[str, Any]:
    """--params as a JSON object, then each key=value on top; a value that isn't JSON is taken as a string."""
    values: dict[str, Any] = {}
    if params_json:
        try:
            loaded = json.loads(params_json)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter(f"not JSON: {exc}", param_hint="--params") from exc
        if not isinstance(loaded, dict):
            raise typer.BadParameter("must be a JSON object", param_hint="--params")
        values.update(loaded)
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise typer.BadParameter(f"{pair!r} isn't key=value", param_hint="--param")
        try:
            values[key] = json.loads(raw)
        except json.JSONDecodeError:
            values[key] = raw
    return values
