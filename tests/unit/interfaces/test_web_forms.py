"""Tests for interfaces.web.forms: a task's form fields from its inputs schema, and the posted form read back."""

from typing import Any

import pytest

from project_action_hub.core.exceptions import InvalidRequestError
from project_action_hub.interfaces.web.forms import (
    CHECKBOX,
    LINES,
    NUMBER,
    SELECT,
    TEXT,
    Field,
    fields_for,
    parse_inputs,
    posted_inputs,
    prefill,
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


def test_posted_inputs_keeps_inputs_apart_from_run_options() -> None:
    # Arrange
    form = {"input.priority": "high", "priority": "5", "input.input.x": "nested", "dry_run": "true"}

    # Act / Assert
    assert posted_inputs(form) == {"priority": "high", "input.x": "nested"}
    assert field("name").form_name == "input.name"


def test_prefill_is_read_back_as_the_same_inputs() -> None:
    # Arrange
    inputs: dict[str, Any] = {
        "name": "Temples",
        "tone": "calm",
        "count": 4,
        "ratio": 0.5,
        "overwrite": True,
        "upload": False,
        "tags": ["x", "y"],
        "sizes": [1, 2],
        "level": 2,
    }

    # Act
    filled = prefill(fields_for(SCHEMA), inputs)

    # Assert
    assert parse_inputs(fields_for(SCHEMA), filled.values) == inputs
    assert (filled.removed, filled.changed) == ((), ())


def test_prefill_whole_number_stored_as_a_fraction_is_entered_whole() -> None:
    assert prefill(fields_for(SCHEMA), {"count": 4.0, "sizes": [2.0]}).values == {"count": "4", "sizes": "2"}


def test_prefill_names_the_inputs_the_task_no_longer_has() -> None:
    # Act
    filled = prefill(fields_for(SCHEMA), {"name": "n", "old": 1, "older": [2]})

    # Assert
    assert (filled.values, filled.removed) == ({"name": "n"}, ("old", "older"))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("name", " padded ", id="outer-spaces"),
        pytest.param("name", "two\nlines", id="line-break-in-a-text-box"),
        pytest.param("name", "", id="empty-text"),
        pytest.param("name", 5, id="type-changed-to-text"),
        pytest.param("count", "many", id="type-changed-to-number"),
        pytest.param("tone", "loud", id="choice-gone"),
        pytest.param("tags", ["a", "", "b"], id="empty-item"),
        pytest.param("tags", ["a\nb"], id="line-break-in-an-item"),
        pytest.param("tags", [], id="empty-array"),
        pytest.param("tags", "ab", id="type-changed-to-array"),
        pytest.param("overwrite", False, id="false-for-a-box-without-a-default"),
    ],
)
def test_prefill_value_the_form_cant_give_back_is_left_out_and_named(name: str, value: object) -> None:
    # Act
    filled = prefill(fields_for(SCHEMA), {name: value})

    # Assert
    assert (filled.values, filled.changed) == ({}, (name,))


def test_prefill_default_that_cant_be_entered_needs_no_note() -> None:
    # Arrange
    schema = {"properties": {"force": {"type": "boolean", "description": "Force", "default": False}}}

    # Act
    filled = prefill(fields_for(schema), {"force": False})

    # Assert
    assert (filled.values, filled.changed) == ({}, ())
