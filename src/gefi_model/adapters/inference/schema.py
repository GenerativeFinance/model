"""The closed JSON Schema subset for tool arguments and structured output.

A schema comes from our own code; a value comes from a model. So a schema is checked completely before any value meets
it, and a value can never make the check slow, recurse without bound or raise anything but a named refusal.
"""

from __future__ import annotations

import re
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Refusal, need_str

MAX_DEPTH = 16
MAX_PATTERN_COST = 10**7  # worst-case backtracking steps, well under a second
FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_KEYWORDS = {
    "object": {"properties", "required", "additionalProperties"},
    "array": {"items", "minItems", "maxItems"},
    "string": {"enum", "minLength", "maxLength", "pattern"},
    "integer": {"enum", "minimum", "maximum"},
    "boolean": set(),
}
_PYTHON = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
_BOUNDS = {"array": ("minItems", "maxItems"), "string": ("minLength", "maxLength"), "integer": ("minimum", "maximum")}


def _pattern(schema: Any, path: str) -> None:
    """Refuse a pattern that model output could make expensive. Every repeat can multiply the work by the length."""
    pattern = schema["pattern"]
    try:
        re.compile(pattern)
    except (re.error, TypeError, RecursionError, OverflowError) as error:
        raise Refusal(f"schema_pattern_invalid:{path}") from error
    if "maxLength" not in schema:
        raise Refusal(f"schema_pattern_unbounded:{path}")
    plain = re.sub(r"\\.", "x", pattern, flags=re.DOTALL)
    plain = re.sub(r"\[\^?\]?[^\]]*\]", "x", plain)
    # A backreference, a lookaround or a repeated group can take exponential time.
    if re.search(r"\\[1-9]", pattern) or re.search(r"\(\?(?!:)", plain) or re.search(r"\)[*+{]", plain):
        raise Refusal(f"schema_pattern_too_costly:{path}")
    repeats, options = len(re.findall(r"[*+{]", plain)), plain.count("?") + plain.count("|")
    if max(schema["maxLength"], 1) ** repeats * 2**options > MAX_PATTERN_COST:
        raise Refusal(f"schema_pattern_too_costly:{path}")


def check_schema(schema: Any, path: str = "$", depth: int = 0) -> Any:
    """Accept a closed JSON Schema subset. Unknown keywords are refused, not ignored."""
    if depth > MAX_DEPTH:
        raise Refusal("schema_too_deep")
    kind = schema.get("type") if isinstance(schema, dict) else None
    if not isinstance(kind, str) or kind not in _KEYWORDS:
        raise Refusal(f"schema_type_unsupported:{path}")
    unknown = sorted(str(name) for name in set(schema) - _KEYWORDS[kind] - {"type", "description"})
    if unknown:
        raise Refusal(f"schema_keyword_unsupported:{path}:{unknown[0]}")
    if kind in _BOUNDS:
        low, high = _BOUNDS[kind]
        floor = None if kind == "integer" else 0
        for name in (low, high):
            if name in schema and (type(schema[name]) is not int or (floor is not None and schema[name] < floor)):
                raise Refusal(f"schema_bound_invalid:{path}")
        if low in schema and high in schema and schema[low] > schema[high]:
            raise Refusal(f"schema_bound_invalid:{path}")
    if "enum" in schema and (
        not isinstance(schema["enum"], list)
        or not schema["enum"]
        or any(type(item) is not _PYTHON[kind] for item in schema["enum"])
    ):
        raise Refusal(f"schema_enum_invalid:{path}")
    if kind == "object":
        if schema.get("additionalProperties") is not False:
            raise Refusal(f"schema_object_not_closed:{path}")
        properties, required = schema.get("properties", {}), schema.get("required", [])
        if (
            not isinstance(properties, dict)
            or not isinstance(required, list)
            or any(not isinstance(name, str) or name not in properties for name in required)
        ):
            raise Refusal(f"schema_required_undeclared:{path}")
        for name, child in properties.items():
            need_str(name, "schema_property_name", FIELD_NAME)
            check_schema(child, f"{path}.{name}", depth + 1)
    elif kind == "array":
        check_schema(schema.get("items"), f"{path}[]", depth + 1)
    elif "pattern" in schema:
        _pattern(schema, path)
    return schema


def check_value(value: Any, schema: Any, path: str = "$") -> Any:
    """Validate `value`. Paths name schema fields only, never text the model chose."""
    kind: str = schema["type"]
    matches: bool = type(value) is _PYTHON[kind]
    if not matches:
        raise Refusal(f"value_type:{path}")
    if "enum" in schema and value not in schema["enum"]:
        raise Refusal(f"value_not_in_enum:{path}")
    if kind == "object":
        properties = schema.get("properties", {})
        if set(value) - set(properties):
            raise Refusal(f"value_unknown_field:{path}")
        for name in schema.get("required", []):
            if name not in value:
                raise Refusal(f"value_missing_field:{path}.{name}")
        for name, item in value.items():
            check_value(item, properties[name], f"{path}.{name}")
    elif kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            raise Refusal(f"value_length:{path}")
        for item in value:
            check_value(item, schema["items"], f"{path}[]")
    elif kind == "string":
        check_text(value, path)
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", len(value)):
            raise Refusal(f"value_length:{path}")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise Refusal(f"value_pattern:{path}")
    elif kind == "integer" and not schema.get("minimum", value) <= value <= schema.get("maximum", value):
        raise Refusal(f"value_range:{path}")
    return value


def check_text(value: str, path: str = "$") -> str:
    """JSON escapes can spell half of a surrogate pair. Such text cannot be stored, digested or sent on."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Refusal(f"value_not_unicode:{path}") from None
    return value
