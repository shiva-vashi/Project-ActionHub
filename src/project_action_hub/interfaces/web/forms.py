"""A repository task's form, made from its inputs JSON Schema, and the posted form read back into typed inputs.

    fields = fields_for(task.inputs)
    entered = posted_inputs(form)            # the inputs' values alone, by input name
    inputs = parse_inputs(fields, entered)   # InvalidRequestError names every value that can't be read
    again = prefill(fields, inputs)          # the same form filled in again, from a stored run's inputs

An input's form name starts with INPUT_PREFIX, so an input called `priority` or `dry_run` never clashes with the run
option of that name.

An optional field left empty is left out of the inputs, so the app's own default applies. Whether the inputs fit the
schema (required inputs, ranges, enums) is checked when the run is queued, by tasks.queue_repo_task().
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from project_action_hub.core.exceptions import InvalidRequestError

TEXT, NUMBER, CHECKBOX, SELECT, LINES = "text", "number", "checkbox", "select", "lines"
TRUE = "true"
INPUT_PREFIX = "input."  # no run option's form name starts with it
MAX_PRIORITY = 2**63 - 1  # what the database's integer holds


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
    def form_name(self) -> str:
        return INPUT_PREFIX + self.name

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


@dataclass(frozen=True)
class Prefill:
    values: dict[str, str]  # input name → what to show in its field
    removed: tuple[str, ...]  # inputs the task no longer has
    changed: tuple[str, ...]  # inputs whose field can't hold the value they had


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


def posted_inputs(form: Mapping[str, str]) -> dict[str, str]:
    """The posted inputs by input name, without the run options."""
    return {name.removeprefix(INPUT_PREFIX): value for name, value in form.items() if name.startswith(INPUT_PREFIX)}


def prefill(fields: list[Field], inputs: Mapping[str, Any]) -> Prefill:
    """What to enter to get `inputs` again. A value that wouldn't come back from the form exactly as it was is left
    out and named, unless leaving it out means the same: it's the input's default."""
    by_name = {field.name: field for field in fields}
    values: dict[str, str] = {}
    changed: list[str] = []
    for name, value in inputs.items():
        field = by_name.get(name)
        if field is None:
            continue
        text = _entered(field, value)
        if text is not None:
            values[name] = text
        elif value != field.default:
            changed.append(name)
    return Prefill(values, removed=tuple(name for name in inputs if name not in by_name), changed=tuple(changed))


def left_out(filled: Prefill, source: str) -> list[str]:
    """What a form couldn't be filled in with from `source`, one sentence each."""
    notes = [f"{name} is no longer an input of this task, so it was left out." for name in filled.removed]
    return notes + [f"{name} can't be entered here as {source} had it, so it was left out." for name in filled.changed]


def _entered(field: Field, value: Any) -> str | None:
    """The text that, entered in `field`, is read back as `value`; None when there's none."""
    if field.widget == SELECT:
        texts = field.choices  # a number's choice may be written differently: 1 for 1.0
    elif field.widget == LINES:
        texts = ("\n".join(_text_as(field.item_type, item) for item in value),) if isinstance(value, list) else ()
    else:
        texts = (_text_as(field.type, value),)
    return next((text for text in texts if _reads_back(field, text, value)), None)


def _reads_back(field: Field, text: str, value: Any) -> bool:
    if field.widget == TEXT and ("\n" in text or "\r" in text):
        return False  # the browser drops line breaks from a text box
    try:
        parsed = parse_inputs([field], {field.name: text})
    except InvalidRequestError:
        return False
    return field.name in parsed and bool(parsed[field.name] == value)


def _text_as(kind: str, value: Any) -> str:
    """`value` as entered in a field of type `kind`: JSON may hold a whole number as 4.0."""
    if kind == "integer" and isinstance(value, float) and value.is_integer():
        return str(int(value))
    return _text(value)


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


def read_priority(text: str) -> int | None:
    """A form's priority; None when it was left empty."""
    if not text.strip():
        return None
    try:
        priority = int(text)
    except ValueError as exc:
        raise InvalidRequestError(f"Priority {text!r} isn't a whole number") from exc
    if abs(priority) > MAX_PRIORITY:
        raise InvalidRequestError(f"Priority {text!r} is too large")
    return priority


def _text(value: Any) -> str:
    return json.dumps(value) if isinstance(value, bool) else str(value)
