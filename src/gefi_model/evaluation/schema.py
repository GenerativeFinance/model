"""A small closed-schema validator for the JSON Schema subset used in eval/protocol-v1/schemas.

Unknown schema keywords are refused, so a schema can never look stricter than what is enforced. The tests compare
verdicts with the `jsonschema` package when it is installed.
"""

from __future__ import annotations

import re
from typing import Any

from .canonical import EvalError

_KEYWORDS = {
    "$schema",
    "$id",
    "title",
    "description",
    "type",
    "properties",
    "required",
    "additionalProperties",
    "enum",
    "const",
    "pattern",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "items",
    "minItems",
    "maxItems",
    "uniqueItems",
    "$defs",
    "$ref",
}
_TYPES: dict[str, Any] = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def _is(value: object, name: str) -> bool:
    if name not in _TYPES:
        raise EvalError("schema_type_unsupported", name)
    return isinstance(value, _TYPES[name]) and not (name == "integer" and isinstance(value, bool))


def _same(left: object, right: object) -> bool:
    return type(left) is type(right) and left == right


def _matches(pattern: str, value: str) -> bool:
    # Python's "$" also matches before a final newline. JSON Schema's does not.
    return re.search(re.sub(r"\$$", lambda _: r"\Z", pattern), value) is not None


def errors(value: Any, schema: dict[str, Any], root: dict[str, Any] | None = None, at: str = "$") -> list[str]:
    root = schema if root is None else root
    unknown = set(schema) - _KEYWORDS
    if unknown:
        raise EvalError("schema_keyword_unsupported", ",".join(sorted(unknown)))
    if "$ref" in schema:
        name = schema["$ref"].removeprefix("#/$defs/")
        if name not in root.get("$defs", {}):
            raise EvalError("schema_ref_unknown", schema["$ref"])
        return errors(value, root["$defs"][name], root, at)
    out: list[str] = []
    if "type" in schema:
        names = [schema["type"]] if isinstance(schema["type"], str) else schema["type"]
        if not any(_is(value, name) for name in names):
            return [f"{at}: expected {'|'.join(names)}"]
    if "const" in schema and not _same(value, schema["const"]):
        out.append(f"{at}: not the required constant")
    if "enum" in schema and not any(_same(value, item) for item in schema["enum"]):
        out.append(f"{at}: not an allowed value")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 1 << 30):
            out.append(f"{at}: length out of range")
        if "pattern" in schema and not _matches(schema["pattern"], value):
            out.append(f"{at}: does not match the pattern")
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and (("minimum" in schema and value < schema["minimum"]) or ("maximum" in schema and value > schema["maximum"]))
    ):
        out.append(f"{at}: out of range")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 1 << 30):
            out.append(f"{at}: item count out of range")
        if schema.get("uniqueItems") and any(_same(a, b) for i, a in enumerate(value) for b in value[:i]):
            out.append(f"{at}: items are not unique")
        if "items" in schema:
            for index, item in enumerate(value):
                out += errors(item, schema["items"], root, f"{at}[{index}]")
    if isinstance(value, dict):
        known = schema.get("properties", {})
        out += [f"{at}.{key}: missing" for key in schema.get("required", []) if key not in value]
        if schema.get("additionalProperties") is False:
            out += [f"{at}.{key}: unknown field" for key in sorted(set(value) - set(known))]
        for key, rule in known.items():
            if key in value:
                out += errors(value[key], rule, root, f"{at}.{key}")
    return out


def require(value: Any, schema: dict[str, Any], what: str) -> None:
    found = errors(value, schema)
    if found:
        raise EvalError("schema_violation", f"{what}: " + "; ".join(found[:5]))
