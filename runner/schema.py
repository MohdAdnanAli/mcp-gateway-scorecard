"""A small JSON Schema subset validator.

It reads schema/results.schema.json and checks the keywords that schema actually
uses: type, required, enum, const, properties, items, additionalProperties.
That is enough to catch a malformed record without pulling a dependency into the
one-command path. It is not a general JSON Schema implementation.
"""

from __future__ import annotations

import json
from pathlib import Path

_TYPE_MAP = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}


def _type_ok(value, expected) -> bool:
    names = expected if isinstance(expected, list) else [expected]
    for name in names:
        py = _TYPE_MAP.get(name)
        if py is None:
            continue
        if name == "integer" and isinstance(value, bool):
            continue
        if isinstance(value, py):
            return True
    return False


def _validate(value, schema: dict, path: str, errors: list[str]) -> None:
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected {schema['const']!r}, got {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not one of {schema['enum']}")
    if "type" in schema and not _type_ok(value, schema["type"]):
        errors.append(f"{path}: expected type {schema['type']}, got {type(value).__name__}")
        return

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required key {key!r}")
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in value:
                _validate(value[key], sub, f"{path}.{key}", errors)
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props and not key.startswith("_"):
                    errors.append(f"{path}: unexpected key {key!r}")
    elif isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            _validate(item, schema["items"], f"{path}[{i}]", errors)


def validate_with(value, schema_path: Path) -> list[str]:
    """Validate any value against any schema file this subset validator can read.

    Used for the test definitions in tests/schema/ as well as run records, so a
    malformed definition is caught before it can produce a row.
    """
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    errors: list[str] = []
    _validate(value, schema, "$", errors)
    return errors


def validate_record(record: dict, schema_path: Path | None = None) -> list[str]:
    schema_path = schema_path or Path(__file__).resolve().parent.parent / "schema" / "results.schema.json"
    return validate_with(record, schema_path)


def validate_file(path: Path) -> list[str]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"{path}: not valid JSON: {exc}"]
    return [f"{path}: {e}" for e in validate_record(record)]
