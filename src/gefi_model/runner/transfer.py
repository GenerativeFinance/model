"""How the output of a guest crosses to the host as one block of bytes.

The host reads it as hostile input. A block that is cut, padded, altered on the way or made for another run is refused
as a whole. That says nothing about its truth: the guest writes the block, so it can write a consistent lie.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from gefi_model.canonical import canonical_bytes, sha256_hex, strict_loads
from gefi_model.errors import ContractError
from gefi_model.policy.common import Denied, path_key
from gefi_model.runner.boundary import GuestLimits, GuestResult

_MARK, _SEAL = b"GEFIOUT1", 32
_HEADER = 1024 * 1024
_KEYS = {"run_id", "exit_code", "log", "artifacts"}


def pack(run_id: str, exit_code: int, log: bytes, artifacts: Mapping[str, bytes]) -> bytes:
    parts = [log, *(artifacts[name] for name in sorted(artifacts))]
    listed = [[name, len(artifacts[name]), sha256_hex(artifacts[name])] for name in sorted(artifacts)]
    header = canonical_bytes(
        {"run_id": run_id, "exit_code": exit_code, "log": [len(log), sha256_hex(log)], "artifacts": listed}
    )
    block = b"".join((_MARK, len(header).to_bytes(4, "big"), header, *parts))
    return block + hashlib.sha256(block).digest()


def largest(limits: GuestLimits) -> int:
    """More bytes than this cannot be a block that the limits allow, so nobody needs to read them."""
    return len(_MARK) + 4 + _HEADER + limits.output_bytes + limits.artifact_bytes + _SEAL


def unpack(raw: bytes, run_id: str, limits: GuestLimits) -> GuestResult:
    try:
        if len(raw) > largest(limits):
            raise Denied("artifact_limit_exceeded")
        return _unpack(raw, run_id, limits)
    except (ContractError, ValueError, TypeError, KeyError, IndexError):
        raise Denied("artifact_integrity_failed") from None


def _unpack(raw: bytes, run_id: str, limits: GuestLimits) -> GuestResult:
    start = len(_MARK) + 4
    block, seal = raw[:-_SEAL], raw[-_SEAL:]
    size = int.from_bytes(raw[len(_MARK) : start], "big")
    if raw[: len(_MARK)] != _MARK or size > _HEADER or hashlib.sha256(block).digest() != seal:
        raise ValueError
    header: dict[str, Any] = strict_loads(block[start : start + size])
    code = header["exit_code"]
    if set(header) != _KEYS or header["run_id"] != run_id or type(code) is not int or not 0 <= code <= 255:
        raise ValueError
    if len(header["artifacts"]) > limits.artifact_files:
        raise Denied("artifact_limit_exceeded")
    place = start + size
    parts: list[bytes] = []
    for length, value in (header["log"], *(item[1:] for item in header["artifacts"])):
        if type(length) is not int or length < 0:
            raise ValueError
        part = block[place : place + length]
        if len(part) != length or sha256_hex(part) != value:
            raise ValueError
        parts.append(part)
        place += length
    names = [path_key(item[0]) for item in header["artifacts"]]
    if place != len(block) or len(set(names)) != len(names):
        raise ValueError
    return GuestResult("exited", code, parts[0], artifacts=dict(zip(names, parts[1:], strict=True)))
