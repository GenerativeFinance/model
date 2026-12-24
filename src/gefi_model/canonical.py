"""Canonical JSON bytes and digests.

UTF-8, keys sorted by code point, no insignificant whitespace, no floats. This is byte-compatible with
`platform/ci/intelligence/canonical.py` in the product repository (see docs/adr/0002), so digests can be compared
across both. Quantities that need fractions travel as integers in a smaller unit or as decimal strings.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from gefi_model.errors import ContractError, ReasonCode

MAX_DOCUMENT_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 64


def _check(value: object, where: str, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise ContractError(ReasonCode.NON_CANONICAL_VALUE, "document is nested too deeply")
    if value is None or isinstance(value, bool | int):
        return
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ContractError(
                ReasonCode.NON_CANONICAL_VALUE, "string is not valid Unicode", detail={"at": where}
            ) from None
        return
    if isinstance(value, float):
        raise ContractError(ReasonCode.NON_CANONICAL_VALUE, "floats have no canonical form", detail={"at": where})
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check(item, f"{where}[{index}]", depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ContractError(ReasonCode.NON_CANONICAL_VALUE, "object keys must be strings", detail={"at": where})
            _check(key, f"{where}.<key>", depth + 1)
            _check(item, f"{where}.{key}", depth + 1)
        return
    raise ContractError(
        ReasonCode.NON_CANONICAL_VALUE,
        f"unsupported type {type(value).__name__}",
        detail={"at": where},
    )


def canonical_bytes(value: object) -> bytes:
    """Return the only byte string that represents `value`."""
    _check(value, "$", 0)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def digest(value: object) -> str:
    return sha256_hex(canonical_bytes(value))


def strict_loads(raw: bytes | str) -> Any:
    """Parse JSON, refusing duplicate keys, floats, NaN, invalid UTF-8 and oversized documents."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        for key, value in items:
            if key in seen:
                raise ContractError(ReasonCode.DUPLICATE_KEY, f"duplicate key {key!r}")
            seen[key] = value
        return seen

    def refuse_number(text: str) -> Any:
        raise ContractError(ReasonCode.NON_CANONICAL_VALUE, f"number {text[:32]!r} is not an integer")

    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ContractError(ReasonCode.INVALID_JSON, "document is too large")
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        value = json.loads(text, object_pairs_hook=pairs, parse_float=refuse_number, parse_constant=refuse_number)
    except UnicodeDecodeError:
        raise ContractError(ReasonCode.INVALID_JSON, "document is not UTF-8") from None
    except (RecursionError, ValueError) as error:
        reason = error.msg if isinstance(error, json.JSONDecodeError) else type(error).__name__
        raise ContractError(ReasonCode.INVALID_JSON, f"malformed JSON: {reason}") from None
    _check(value, "$", 0)
    return value
