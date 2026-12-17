"""A repository task's form, made from its inputs JSON Schema, and the posted form read back into typed inputs.

    fields = fields_for(task.inputs)
    inputs = parse_inputs(fields, form)   # InvalidRequestError names every value that can't be read

An optional field left empty is left out of the inputs, so the app's own default applies. Whether the inputs fit the
schema (required inputs, ranges, enums) is checked when the run is queued, by tasks.queue_repo_task().
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from project_action_hub.core.tasking import InvalidRequestError

TEXT, NUMBER, CHECKBOX, SELECT, LINES = "text", "number", "checkbox", "select", "lines"
TRUE = "true"


@dataclass(frozen=True)
class Field:
    name: str
    type: str  # the schema type: string, integer, number, boolean, array
    widget: str  # text, number, checkbox, select or lines (a text area, one item per line)
    description: str
    required: bool
    default: Any = None
    choices: tuple[str, ...] = ()  # a select's values; "" first for an optional one
    item_type: str = "string"  # an array's items
    minimum: float | None = None
    maximum: float | None = None

    @property
    def step(self) -> str:
        return "1" if self.type == "integer" else "any"

    @property
    def placeholder(self) -> str:
        """The default, shown in an empty field."""
        if self.default is None:
            return ""
        if isinstance(self.default, list):
            return "\n".join(_text(v) for v in self.default)
        return _text(self.default)

    def shown(self, values: Mapping[str, str]) -> str:
        """The field's value as entered last time, to show it again."""
        return values.get(self.name, "")


def fields_for(schema: Mapping[str, Any]) -> list[Field]:
    """One field per input, in the schema's order: required inputs first."""
    required = set(schema.get("required", ()))
    properties: Mapping[str, Any] = schema.get("properties", {})
    fields = [_field(name, spec, required=name in required) for name, spec in properties.items()]
    return sorted(fields, key=lambda f: not f.required)


def _field(name: str, spec: Mapping[str, Any], *, required: bool) -> Field:
    kind = spec["type"]
    default = spec.get("default")
    common: dict[str, Any] = {
        "name": name,
        "type": kind,
        "description": spec.get("description", ""),
        "required": required,
        "default": default,
    }
    if "enum" in spec:
        choices = tuple(_text(v) for v in spec["enum"])
        return Field(widget=SELECT, choices=choices if required else ("", *choices), **common)
    if kind == "boolean":
        if default is True:  # a checkbox couldn't say false: offer the default, true and false
            return Field(widget=SELECT, choices=("", TRUE, "false"), **common)
        return Field(widget=CHECKBOX, **common)
    if kind in ("integer", "number"):
        return Field(widget=NUMBER, minimum=spec.get("minimum"), maximum=spec.get("maximum"), **common)
    if kind == "array":
        return Field(widget=LINES, item_type=spec.get("items", {}).get("type", "string"), **common)
    return Field(widget=TEXT, **common)


def parse_inputs(fields: list[Field], form: Mapping[str, str]) -> dict[str, Any]:
    """The posted values as typed inputs. Raises InvalidRequestError naming every value that can't be read."""
    inputs: dict[str, Any] = {}
    problems: list[str] = []
    for field in fields:
        raw = form.get(field.name, "")
        if field.widget == CHECKBOX:
            if raw == TRUE:
                inputs[field.name] = True
            continue
        if not raw.strip():
            continue
        try:
            inputs[field.name] = _value(field, raw)
        except ValueError as exc:
            problems.append(f"{field.name}: {exc}")
    if problems:
        raise InvalidRequestError(f"Invalid inputs: {'; '.join(problems)}")
    return inputs


def _value(field: Field, raw: str) -> Any:
    if field.widget == LINES:
        return [_typed(field.item_type, line.strip()) for line in raw.splitlines() if line.strip()]
    return _typed(field.type, raw.strip())


def _typed(kind: str, text: str) -> Any:
    if kind == "integer":
        try:
            return int(text)
        except ValueError:
            raise ValueError(f"{text!r} isn't a whole number") from None
    if kind == "number":
        try:
            return float(text)
        except ValueError:
            raise ValueError(f"{text!r} isn't a number") from None
    if kind == "boolean":
        if text not in (TRUE, "false"):
            raise ValueError(f"{text!r} isn't true or false")
        return text == TRUE
    return text


def _text(value: Any) -> str:
    return json.dumps(value) if isinstance(value, bool) else str(value)
