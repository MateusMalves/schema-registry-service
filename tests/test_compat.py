from __future__ import annotations

import copy

from app.compat import (
    check_compatibility,
    fingerprint,
    validate_payload,
    validate_schema,
)
from tests.conftest import V1


def variant(**changes):
    schema = copy.deepcopy(V1)
    for key, value in changes.items():
        if key == "properties":
            schema["properties"].update(value)
        elif value is None:
            schema.pop(key, None)
        else:
            schema[key] = value
    return schema


def rules(violations):
    return {v.rule for v in violations}


# --- schema structure -------------------------------------------------------


def test_valid_schema_passes():
    assert validate_schema(V1) == []


def test_unsupported_keyword_is_rejected_not_ignored():
    schema = variant(properties={"service": {"type": "string", "pattern": "^a"}})
    errors = validate_schema(schema)
    assert any("unsupported keyword" in e for e in errors)


def test_required_must_exist_in_properties():
    schema = variant(required=["service", "missing"])
    assert any("not in properties" in e for e in validate_schema(schema))


def test_root_must_be_object():
    assert validate_schema({"type": "string"})


def test_enum_values_must_match_type_and_be_unique():
    bad_type = variant(properties={"level": {"type": "string", "enum": [1]}})
    dup = variant(properties={"level": {"type": "string", "enum": ["a", "a"]}})
    assert validate_schema(bad_type)
    assert validate_schema(dup)


def test_fingerprint_is_key_order_insensitive():
    reordered = dict(reversed(list(V1.items())))
    assert fingerprint(V1) == fingerprint(reordered)


# --- compatibility ----------------------------------------------------------


def test_adding_optional_property_is_backward_compatible():
    new = variant(properties={"trace_id": {"type": "string"}})
    assert check_compatibility(V1, new, "BACKWARD") == []
    # FULL also holds when neither side forbids additional properties;
    # with additionalProperties=false on the old schema it does not (see
    # test_additional_properties_false_blocks_new_writer_fields).
    old_open = variant(additionalProperties=None)
    new_open = copy.deepcopy(new)
    del new_open["additionalProperties"]
    assert check_compatibility(old_open, new_open, "FULL") == []


def test_adding_required_property_breaks_backward():
    new = variant(
        properties={"trace_id": {"type": "string"}},
        required=["service", "level", "trace_id"],
    )
    violations = check_compatibility(V1, new, "BACKWARD")
    assert rules(violations) == {"backward_required_added"}
    assert violations[0].path == "$.trace_id"


def test_removing_required_property_breaks_forward_not_backward():
    # With additionalProperties open on both sides. (If the new schema
    # forbids additional properties, removing a field also breaks
    # BACKWARD, because old data still carries the field.)
    old = variant(additionalProperties=None)
    new = variant(required=["service"], additionalProperties=None)
    del new["properties"]["level"]
    assert check_compatibility(old, new, "BACKWARD") == []
    assert "forward_required_added" in rules(
        check_compatibility(old, new, "FORWARD")
    )


def test_making_required_optional_breaks_forward():
    new = variant(required=["service"])
    assert check_compatibility(V1, new, "BACKWARD") == []
    assert check_compatibility(V1, new, "FORWARD")


def test_integer_to_number_widening_directions():
    new = variant(properties={"latency_ms": {"type": "number"}})
    assert check_compatibility(V1, new, "BACKWARD") == []
    assert rules(check_compatibility(V1, new, "FORWARD")) == {
        "forward_type_change"
    }
    # and the reverse change flips which direction breaks
    assert check_compatibility(new, V1, "FORWARD") == []
    assert check_compatibility(new, V1, "BACKWARD")


def test_type_change_breaks_both_directions():
    new = variant(properties={"service": {"type": "integer"}})
    assert check_compatibility(V1, new, "FULL")


def test_enum_narrowing_breaks_backward_widening_breaks_forward():
    narrowed = variant(
        properties={"level": {"type": "string", "enum": ["info", "warn"]}}
    )
    widened = variant(
        properties={
            "level": {"type": "string", "enum": ["info", "warn", "error", "debug"]}
        }
    )
    assert rules(check_compatibility(V1, narrowed, "BACKWARD")) == {
        "backward_enum_narrowed"
    }
    assert check_compatibility(V1, narrowed, "FORWARD") == []
    assert check_compatibility(V1, widened, "BACKWARD") == []
    assert rules(check_compatibility(V1, widened, "FORWARD")) == {
        "forward_enum_narrowed"
    }


def test_none_mode_allows_anything():
    new = variant(required=["service", "level", "latency_ms"])
    assert check_compatibility(V1, new, "NONE") == []


def test_nested_object_and_array_recursion():
    old = {
        "type": "object",
        "properties": {
            "tags": {"type": "array", "items": {"type": "integer"}},
            "meta": {
                "type": "object",
                "properties": {"region": {"type": "string"}},
                "required": ["region"],
            },
        },
        "required": ["tags"],
    }
    new = copy.deepcopy(old)
    new["properties"]["tags"]["items"] = {"type": "string"}
    new["properties"]["meta"]["properties"]["zone"] = {"type": "string"}
    new["properties"]["meta"]["required"] = ["region", "zone"]
    violations = check_compatibility(old, new, "BACKWARD")
    paths = {v.path for v in violations}
    assert paths == {"$.tags[]", "$.meta.zone"}


def test_additional_properties_false_blocks_new_writer_fields():
    # V1 forbids additional properties: under FORWARD, old readers reject
    # payloads carrying the new optional field.
    new = variant(properties={"trace_id": {"type": "string"}})
    violations = check_compatibility(V1, new, "FORWARD")
    assert rules(violations) == {"forward_additional_properties"}


# --- payload validation -----------------------------------------------------


def test_payload_valid():
    payload = {"service": "api", "level": "warn", "latency_ms": 3}
    assert validate_payload(V1, payload) == []


def test_payload_missing_required_and_bad_enum_and_extra():
    errors = validate_payload(V1, {"level": "debug", "surprise": 1})
    paths = {e["path"] for e in errors}
    assert paths == {"$.service", "$.level", "$.surprise"}


def test_payload_bool_is_not_integer():
    payload = {"service": "api", "level": "info", "latency_ms": True}
    errors = validate_payload(V1, payload)
    assert [e["path"] for e in errors] == ["$.latency_ms"]


def test_payload_nested_and_array_errors_have_paths():
    schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "integer"}},
                    "required": ["id"],
                },
            }
        },
        "required": ["items"],
    }
    errors = validate_payload(schema, {"items": [{"id": 1}, {"id": "x"}, {}]})
    assert {e["path"] for e in errors} == {"$.items[1].id", "$.items[2].id"}
