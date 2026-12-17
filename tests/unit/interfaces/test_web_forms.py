"""Tests for interfaces.web.forms: a task's form fields from its inputs schema, and the posted form read back."""

from typing import Any

import pytest

from project_action_hub.core.tasking import InvalidRequestError
from project_action_hub.interfaces.web.forms import (
    CHECKBOX,
    LINES,
    NUMBER,
    SELECT,
    TEXT,
    Field,
    fields_for,
    parse_inputs,
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["name"],
    "properties": {
        "tone": {"type": "string", "description": "The tone", "enum": ["calm", "bright"]},
        "name": {"type": "string", "description": "The name"},
        "count": {"type": "integer", "description": "How many", "minimum": 1, "maximum": 9, "default": 3},
        "ratio": {"type": "number", "description": "A ratio"},
        "overwrite": {"type": "boolean", "description": "Overwrite"},
        "upload": {"type": "boolean", "description": "Upload", "default": True},
        "tags": {"type": "array", "description": "Tags", "items": {"type": "string"}, "default": ["a", "b"]},
        "sizes": {"type": "array", "description": "Sizes", "items": {"type": "integer"}},
        "level": {"type": "integer", "description": "Level", "enum": [1, 2]},
    },
}


def field(name: str) -> Field:
    return next(f for f in fields_for(SCHEMA) if f.name == name)


def test_fields_for_puts_required_first_and_picks_a_widget_per_type() -> None:
    # Act
    fields = fields_for(SCHEMA)

    # Assert
    assert [(f.name, f.widget, f.required) for f in fields] == [
        ("name", TEXT, True),
        ("tone", SELECT, False),
        ("count", NUMBER, False),
        ("ratio", NUMBER, False),
        ("overwrite", CHECKBOX, False),
        ("upload", SELECT, False),
        ("tags", LINES, False),
        ("sizes", LINES, False),
        ("level", SELECT, False),
    ]


def test_fields_for_keeps_choices_ranges_and_defaults() -> None:
    # Act / Assert
    assert field("tone").choices == ("", "calm", "bright")
    assert field("upload").choices == ("", "true", "false")
    assert field("level").choices == ("", "1", "2")
    assert (field("count").minimum, field("count").maximum, field("count").step) == (1, 9, "1")
    assert field("ratio").step == "any"
    assert (field("count").placeholder, field("upload").placeholder, field("tags").placeholder) == ("3", "true", "a\nb")
    assert field("name").placeholder == ""
    assert field("sizes").item_type == "integer"


def test_fields_for_required_enum_has_no_empty_choice() -> None:
    # Arrange
    schema = {"type": "object", "required": ["tone"], "properties": {"tone": SCHEMA["properties"]["tone"]}}

    # Act
    fields = fields_for(schema)

    # Assert
    assert fields[0].choices == ("calm", "bright")


def test_parse_inputs_types_every_value_and_leaves_empty_ones_out() -> None:
    # Arrange
    form = {
        "name": " Temples ",
        "tone": "calm",
        "count": "4",
        "ratio": "0.5",
        "overwrite": "true",
        "upload": "false",
        "tags": "x\n\n y \n",
        "sizes": "1\n2",
        "level": "",
    }

    # Act
    inputs = parse_inputs(fields_for(SCHEMA), form)

    # Assert
    assert inputs == {
        "name": "Temples",
        "tone": "calm",
        "count": 4,
        "ratio": 0.5,
        "overwrite": True,
        "upload": False,
        "tags": ["x", "y"],
        "sizes": [1, 2],
    }


def test_parse_inputs_unchecked_box_and_blank_fields_are_left_out() -> None:
    assert parse_inputs(fields_for(SCHEMA), {"name": "n", "count": "  "}) == {"name": "n"}


@pytest.mark.parametrize(
    ("form", "message"),
    [
        pytest.param({"count": "many"}, "count: 'many' isn't a whole number", id="integer"),
        pytest.param({"ratio": "half"}, "ratio: 'half' isn't a number", id="number"),
        pytest.param({"upload": "maybe"}, "upload: 'maybe' isn't true or false", id="boolean"),
        pytest.param({"sizes": "1\nbig"}, "sizes: 'big' isn't a whole number", id="array-item"),
    ],
)
def test_parse_inputs_unreadable_value_raises_naming_it(form: dict[str, str], message: str) -> None:
    # Act / Assert
    with pytest.raises(InvalidRequestError, match=message):
        parse_inputs(fields_for(SCHEMA), form)


def test_parse_inputs_names_every_unreadable_value() -> None:
    # Act / Assert
    with pytest.raises(InvalidRequestError, match=r"count: .*; ratio: "):
        parse_inputs(fields_for(SCHEMA), {"count": "x", "ratio": "y"})


def test_field_shown_returns_what_was_entered() -> None:
    assert (field("name").shown({"name": "typed"}), field("tone").shown({})) == ("typed", "")
