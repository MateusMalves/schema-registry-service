"""Compatibility checking and payload validation for a JSON-Schema subset.

Supported subset (anything else is rejected loudly instead of being
silently ignored, so a schema never *looks* enforced when it is not):

- root and nested ``type: object`` with ``properties``, ``required`` and
  ``additionalProperties`` (boolean only)
- scalar types: ``string``, ``integer``, ``number``, ``boolean``
- ``type: array`` with a single ``items`` schema
- ``enum`` on scalar properties
- ``title`` / ``description`` annotations anywhere

Compatibility semantics follow the usual schema-registry convention:

- BACKWARD: data written with the *previous* schema can be read with the
  *new* one (consumers upgrade first).
- FORWARD: data written with the *new* schema can be read with the
  *previous* one (producers upgrade first).
- FULL: both directions. NONE: no check.

Rules derived from those definitions, per property present in either schema:

- Adding a required property breaks BACKWARD (old data may not have it).
- Removing a property that was required, or making it optional, breaks
  FORWARD (new data may not have what old readers require).
- ``integer`` -> ``number`` is a widening: old integer data is readable as
  number (BACKWARD ok), but new number data is not readable as integer
  (FORWARD break). The reverse is symmetric.
- Any other type change breaks both directions.
- Narrowing an ``enum`` (dropping values) breaks BACKWARD; widening it
  (adding values) breaks FORWARD.
- Nested objects and array items are checked recursively.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

SCALAR_TYPES = {"string", "integer", "number", "boolean"}
ALLOWED_KEYS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "title",
    "description",
}
MODES = {"BACKWARD", "FORWARD", "FULL", "NONE"}


@dataclass
class Violation:
    path: str
    rule: str
    message: str

    def as_dict(self) -> dict:
        return {"path": self.path, "rule": self.rule, "message": self.message}


@dataclass
class SchemaError(Exception):
    errors: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return "; ".join(self.errors)


def fingerprint(schema: dict) -> str:
    canonical = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def validate_schema(schema: object, path: str = "$", *, root: bool = True) -> list[str]:
    """Return structural errors for a candidate schema (empty = valid)."""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path}: schema must be an object"]
    unknown = set(schema) - ALLOWED_KEYS
    if unknown:
        errors.append(
            f"{path}: unsupported keyword(s) {sorted(unknown)}; "
            f"supported: {sorted(ALLOWED_KEYS)}"
        )
    type_ = schema.get("type")
    if root and type_ != "object":
        errors.append(f"{path}: root schema must have type 'object'")
    if type_ not in SCALAR_TYPES | {"object", "array"}:
        errors.append(f"{path}: missing or unsupported type {type_!r}")
        return errors

    if type_ == "object":
        props = schema.get("properties", {})
        if not isinstance(props, dict) or not props:
            errors.append(f"{path}: object schema needs non-empty 'properties'")
            props = {}
        required = schema.get("required", [])
        if not isinstance(required, list) or not all(
            isinstance(r, str) for r in required
        ):
            errors.append(f"{path}: 'required' must be a list of strings")
            required = []
        for name in required:
            if name not in props:
                errors.append(f"{path}: required property {name!r} not in properties")
        if "additionalProperties" in schema and not isinstance(
            schema["additionalProperties"], bool
        ):
            errors.append(f"{path}: 'additionalProperties' must be a boolean")
        for name, sub in props.items():
            errors.extend(validate_schema(sub, f"{path}.{name}", root=False))
    elif type_ == "array":
        if "items" not in schema:
            errors.append(f"{path}: array schema needs 'items'")
        else:
            errors.extend(validate_schema(schema["items"], f"{path}[]", root=False))
    else:  # scalar
        if "enum" in schema:
            enum = schema["enum"]
            if not isinstance(enum, list) or not enum:
                errors.append(f"{path}: 'enum' must be a non-empty list")
            elif len({json.dumps(v, sort_keys=True) for v in enum}) != len(enum):
                errors.append(f"{path}: 'enum' contains duplicate values")
            else:
                for value in enum:
                    if not _type_matches(type_, value):
                        errors.append(
                            f"{path}: enum value {value!r} is not of type {type_}"
                        )
    if "enum" in schema and type_ in {"object", "array"}:
        errors.append(f"{path}: 'enum' is only supported on scalar types")
    return errors


def _type_matches(type_: str, value: object) -> bool:
    if type_ == "boolean":
        return isinstance(value, bool)
    if type_ == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_ == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if type_ == "string":
        return isinstance(value, str)
    if type_ == "object":
        return isinstance(value, dict)
    if type_ == "array":
        return isinstance(value, list)
    return False


def validate_payload(schema: dict, payload: object, path: str = "$") -> list[dict]:
    """Validate a payload against a (previously validated) schema."""
    errors: list[dict] = []
    type_ = schema["type"]
    if not _type_matches(type_, payload):
        return [
            {
                "path": path,
                "message": f"expected {type_}, got {type(payload).__name__}",
            }
        ]
    if "enum" in schema and payload not in schema["enum"]:
        errors.append(
            {"path": path, "message": f"value {payload!r} not in enum {schema['enum']}"}
        )
    if type_ == "object":
        assert isinstance(payload, dict)
        props = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in payload:
                errors.append(
                    {"path": f"{path}.{name}", "message": "required property missing"}
                )
        for name, value in payload.items():
            if name in props:
                errors.extend(validate_payload(props[name], value, f"{path}.{name}"))
            elif schema.get("additionalProperties") is False:
                errors.append(
                    {
                        "path": f"{path}.{name}",
                        "message": "additional property not allowed",
                    }
                )
    elif type_ == "array":
        assert isinstance(payload, list)
        for i, item in enumerate(payload):
            errors.extend(validate_payload(schema["items"], item, f"{path}[{i}]"))
    return errors


def check_compatibility(old: dict, new: dict, mode: str) -> list[Violation]:
    """Violations that registering ``new`` after ``old`` would introduce."""
    if mode not in MODES:
        raise ValueError(f"unknown compatibility mode {mode!r}")
    if mode == "NONE":
        return []
    violations: list[Violation] = []
    if mode in {"BACKWARD", "FULL"}:
        violations.extend(_check_direction(old, new, "BACKWARD", "$"))
    if mode in {"FORWARD", "FULL"}:
        violations.extend(_check_direction(new, old, "FORWARD", "$"))
    return violations


def _check_direction(
    writer: dict, reader: dict, direction: str, path: str
) -> list[Violation]:
    """Can ``reader`` read data written under ``writer``?

    BACKWARD calls this with (old, new); FORWARD with (new, old). Keeping a
    single direction primitive avoids the classic bug of implementing the
    two modes as near-duplicate code that drifts apart.
    """
    violations: list[Violation] = []
    w_type, r_type = writer["type"], reader["type"]

    if w_type != r_type:
        # integer data is readable as number, never the reverse.
        if not (w_type == "integer" and r_type == "number"):
            violations.append(
                Violation(
                    path,
                    f"{direction.lower()}_type_change",
                    f"{direction}: type changes from {w_type} (writer) to "
                    f"{r_type} (reader), which cannot read existing data",
                )
            )
        return violations

    if w_type == "object":
        w_props = writer.get("properties", {})
        r_props = reader.get("properties", {})
        w_required = set(writer.get("required", []))
        r_required = set(reader.get("required", []))
        for name in sorted(r_required - w_required):
            violations.append(
                Violation(
                    f"{path}.{name}",
                    f"{direction.lower()}_required_added",
                    f"{direction}: reader requires {name!r} but writer does "
                    "not guarantee it",
                )
            )
        for name in sorted(set(w_props) & set(r_props)):
            violations.extend(
                _check_direction(
                    w_props[name], r_props[name], direction, f"{path}.{name}"
                )
            )
        if reader.get("additionalProperties") is False:
            for name in sorted(set(w_props) - set(r_props)):
                violations.append(
                    Violation(
                        f"{path}.{name}",
                        f"{direction.lower()}_additional_properties",
                        f"{direction}: writer may emit {name!r} but reader "
                        "forbids additional properties",
                    )
                )
    elif w_type == "array":
        violations.extend(
            _check_direction(writer["items"], reader["items"], direction, f"{path}[]")
        )
    else:  # scalar: enum of the writer must fit inside the reader's enum
        w_enum = writer.get("enum")
        r_enum = reader.get("enum")
        if r_enum is not None:
            if w_enum is None:
                violations.append(
                    Violation(
                        path,
                        f"{direction.lower()}_enum_restricted",
                        f"{direction}: reader restricts values to {r_enum} but "
                        "writer allows any value",
                    )
                )
            else:
                extra = [v for v in w_enum if v not in r_enum]
                if extra:
                    violations.append(
                        Violation(
                            path,
                            f"{direction.lower()}_enum_narrowed",
                            f"{direction}: writer may emit {extra} which the "
                            f"reader enum {r_enum} does not accept",
                        )
                    )
    return violations
