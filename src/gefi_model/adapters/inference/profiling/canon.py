"""Canonical JSON, domain-tagged digests and named refusals.

Byte-compatible with the GeFi INT-09 contracts: UTF-8, sorted keys, no whitespace, floats refused, and SHA-256 over
``domain + NUL + canonical JSON``. Sizes are integer bytes, times integer microseconds, money integer microdollars and
ratios integer thousandths, so a digest never depends on float formatting. `tests/inference/test_upstream.py`
compares this module with a real GeFi checkout when one is available.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from gefi_model.canonical import canonical_bytes
from gefi_model.errors import ContractError, GefiModelError

Record = dict[str, Any]
"""A plain JSON object. Closed validators check its keys, so it stays readable next to the upstream records."""
HEX64 = re.compile(r"[a-f0-9]{64}")
FIELD = re.compile(r"[a-z][a-z0-9_]{0,39}")
IDENT = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


class Refusal(GefiModelError):
    """A named refusal. `reason` is the stable code, optionally followed by `:` and what it is about."""

    def __init__(self, reason: str) -> None:
        code, _, about = reason.partition(":")
        super().__init__(code, reason, detail={"about": about} if about else None)
        self.reason = reason


def canonical(value: Any) -> bytes:
    """The shared canonical bytes; a value without one is refused by name."""
    try:
        return canonical_bytes(value)
    except ContractError as error:
        raise Refusal(f"{error.code}:{error.detail.get('at', '$')}") from None


def digest(domain: str, value: Any) -> str:
    return hashlib.sha256(domain.encode() + b"\0" + canonical(value)).hexdigest()


def seal(body: Record) -> Record:
    """Return `body` with a `digest` over everything else, tagged by its own schema."""
    if "digest" in body:
        raise Refusal("already_sealed")
    return {**body, "digest": digest(body["schema"], body)}


def check_seal(value: Any, schema: str) -> Record:
    """Return `value` if it is an unmodified sealed record of `schema`. A digest is not a signature."""
    if not isinstance(value, dict) or value.get("schema") != schema:
        raise Refusal(f"record_malformed:{schema}")
    body = {key: item for key, item in value.items() if key != "digest"}
    if value.get("digest") != digest(schema, body):
        raise Refusal(f"record_digest_mismatch:{schema}")
    return value


def strict_loads(raw: str | bytes | bytearray) -> Any:
    """Parse JSON, refusing duplicate keys, NaN and Infinity, and invalid UTF-8."""

    def pairs(items: Any) -> Any:
        out = {}
        for key, value in items:
            if key in out:
                raise Refusal("json_duplicate_key")  # the key may be model output, so it is not quoted
            out[key] = value
        return out

    def constant(name: str) -> None:
        raise Refusal(f"json_non_finite:{name}")

    try:
        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
        return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError) as error:  # ValueError also covers integers too long to convert
        raise Refusal("json_malformed") from error


def need_int(value: Any, name: str, minimum: int = 0, maximum: Any = None) -> int:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise Refusal(f"{name}_invalid")
    return value


def need_str(value: Any, name: str, pattern: Any = None) -> str:
    if not isinstance(value, str) or not value or (pattern is not None and not pattern.fullmatch(value)):
        raise Refusal(f"{name}_invalid")
    return value


def need_keys(value: Any, name: str, required: Any, optional: Any = ()) -> Record:
    """A closed object: every required key, nothing unknown."""
    if not isinstance(value, dict):
        raise Refusal(f"{name}_malformed")
    missing = sorted(set(required) - set(value))
    if missing:
        raise Refusal(f"{name}_missing:{missing[0]}")
    unknown = sorted(set(value) - set(required) - set(optional))
    if unknown:
        # Name the field only when it looks like one: an unknown key is input, and refusals are logged.
        shown = f":{unknown[0]}" if FIELD.fullmatch(unknown[0]) else ""
        raise Refusal(f"{name}_unknown_field{shown}")
    return value


def when(text: str, name: str = "timestamp") -> datetime:
    need_str(text, name, TIMESTAMP)
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as error:
        raise Refusal(f"{name}_invalid") from error


def ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def percentile(values: Sequence[int], milli: int) -> int | None:
    """Nearest-rank percentile of integers, `milli` in thousandths. None for no data."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, ceil_div(milli * len(ordered), 1000) - 1)]
