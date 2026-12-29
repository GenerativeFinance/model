"""Checks an audit archive of the Cloudflare connector with code that shares nothing with the code that made it.

`connectors/cloudflare/audit/archive.ts` writes the folder. This needs the folder, the host's public key and the digest
that was noted elsewhere. It needs no ledger, no secret and no network, and it changes nothing.

    python -m gefi_model.policy.archive FOLDER KEY_ID PUBLIC_KEY_HEX NOTED_DIGEST

It shows what the host recorded, not what the provider did.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.errors import GefiModelError
from gefi_model.policy.signing import OpenSsl, usable_key

_CONTEXT = b"gefi.cloudflare.host-statement.v1\0"
_CONTRACT, _POINT = "gefi.cloudflare.audit-archive.v1", "gefi.cloudflare.audit-checkpoint.v1"
_HEX, _SIGNATURE = re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{128}")
_CHAIN = re.compile(r"[a-z_][a-z0-9-]{0,62}")
_POINTS = "checkpoints.jsonl"
_FIELDS = {"contract", "integration", "made_at", "epoch", "previous", "chains", "checkpoints", "files"}
_POINT_FIELDS = {"contract", "seq", "previous", "at", "epoch", "heads", "register_head", "restored"}


@dataclass(frozen=True)
class Finding:
    """`kind` has the same words and meaning as in `archive.ts`."""

    kind: str
    about: str


class _Bad(Exception):
    """Something does not have its form. It never leaves this module."""


def _need(condition: object) -> None:
    if not condition:
        raise _Bad


def _record(value: object, fields: set[str]) -> dict[str, Any]:
    _need(isinstance(value, dict) and set(value) == fields)
    return value  # type: ignore[return-value]


def _hash(value: object) -> str:
    _need(isinstance(value, str) and _HEX.fullmatch(value))
    return value  # type: ignore[return-value]


def _count(value: object) -> int:
    _need(type(value) is int and value >= 0)
    return value  # type: ignore[return-value]


class _Host:
    def __init__(self, keys: Mapping[str, bytes], verifier: OpenSsl) -> None:
        self._keys, self._verifier = dict(keys), verifier
        _need(all(usable_key(raw) for raw in self._keys.values()))

    def open(self, raw: bytes) -> dict[str, Any]:
        statement = _record(strict_loads(raw), {"body", "key_id", "signature"})
        key_id, signature = statement["key_id"], statement["signature"]
        _need(isinstance(key_id, str) and key_id in self._keys)
        _need(isinstance(signature, str) and _SIGNATURE.fullmatch(signature))
        message = _CONTEXT + key_id.encode() + b"\0" + canonical_bytes(statement["body"])
        _need(self._verifier.verify(self._keys[key_id], message, bytes.fromhex(signature)))
        _need(isinstance(statement["body"], dict))
        return statement["body"]  # type: ignore[no-any-return]


def _heads(values: object) -> dict[str, tuple[int, str]]:
    _need(isinstance(values, list))
    out = {}
    for value in values:  # type: ignore[attr-defined]
        item = _record(value, {"chain", "seq", "digest"})
        _need(isinstance(item["chain"], str) and _CHAIN.fullmatch(item["chain"]) and _count(item["seq"]) > 0)
        _need(item["chain"] not in out)
        out[item["chain"]] = (item["seq"], _hash(item["digest"]))
    return out


def _lines(raw: bytes) -> list[bytes]:
    _need(not raw or raw.endswith(b"\n"))
    return raw.split(b"\n")[:-1]


def _remember(signed: dict[str, dict[int, str]], heads: dict[str, tuple[int, str]]) -> None:
    for chain, (seq, value) in heads.items():
        known = signed.setdefault(chain, {})
        _need(known.get(seq, value) == value)
        known[seq] = value


def _points(raw: bytes, host: _Host) -> tuple[int, str | None, dict[str, dict[int, str]]]:
    """How many checkpoints there are, the digest of the last one, and every head that still counts."""
    previous: str | None = None
    signed: dict[str, dict[int, str]] = {}
    lines = _lines(raw)
    for number, line in enumerate(lines, 1):
        point = _record(host.open(line), _POINT_FIELDS)
        _need(point["contract"] == _POINT and _count(point["seq"]) == number and point["previous"] == previous)
        if point["restored"] is not None:  # What came after the backup is gone, and its heads count no more.
            restore = _record(point["restored"], {"manifest_digest", "heads"})
            _hash(restore["manifest_digest"])
            kept = _heads(restore["heads"])
            for chain, known in signed.items():
                end = kept[chain][0] if chain in kept else 0
                signed[chain] = {seq: value for seq, value in known.items() if seq <= end}
            _remember(signed, kept)
        _remember(signed, _heads(point["heads"]))
        previous = digest(point)
    return len(lines), previous, signed


def _events(raw: bytes, chain: str) -> list[str]:
    """The digest of every event, if each one follows from the one before."""
    out: list[str] = []
    for number, line in enumerate(_lines(raw), 1):
        event = strict_loads(line)
        _need(isinstance(event, dict) and canonical_bytes(event) == line)
        _need(event.get("chain") == chain and type(event.get("seq")) is int and event["seq"] == number)
        _need("previous" in event and event["previous"] == (out[-1] if out else None))
        out.append(sha256_hex(line))
    return out


def _manifest(folder: Path, host: _Host) -> dict[str, Any]:
    body = _record(host.open((folder / "manifest.json").read_bytes()), _FIELDS)
    _need(body["contract"] == _CONTRACT and body["integration"] in ("mock", "sandbox"))
    for item in body["chains"]:
        _record(item, {"chain", "events", "head"})
        _need(isinstance(item["chain"], str) and _CHAIN.fullmatch(item["chain"]) and _count(item["events"]) > 0)
        _hash(item["head"])
    _need(len(body["chains"]) == len({item["chain"] for item in body["chains"]}))
    points = _record(body["checkpoints"], {"count", "head"})
    if _count(points["count"]):
        _hash(points["head"])
    else:
        _need(points["head"] is None)
    for item in body["files"]:
        _record(item, {"name", "sha256", "bytes"})
        _need(isinstance(item["name"], str))
        _hash(item["sha256"])
        _count(item["bytes"])
    return body


def check_archive(folder: Path, keys: Mapping[str, bytes], noted: str, verifier: OpenSsl) -> tuple[Finding, ...]:
    """Everything that is wrong with the folder. Empty means that nothing was found. `keys` are raw public keys."""
    try:
        host = _Host(keys, verifier)
        body = _manifest(folder, host)
    except (_Bad, GefiModelError, OSError, TypeError):
        return (Finding("manifest", "manifest.json"),)
    found: list[Finding] = []
    if digest(body) != noted:
        found.append(Finding("manifest", "not the one that was noted"))
    names = [item["name"] for item in body["files"]]
    if names != sorted([*(f"chain-{item['chain']}.jsonl" for item in body["chains"]), _POINTS]):
        return (*found, Finding("manifest", "files"))
    present = {path.name for path in folder.iterdir()}
    found += [Finding("file", name) for name in sorted(present - {*names, "manifest.json"})]
    content: dict[str, bytes] = {}
    for item in body["files"]:
        path = folder / item["name"]
        raw = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        if raw is None or len(raw) != item["bytes"] or sha256_hex(raw) != item["sha256"]:
            found.append(Finding("file", item["name"]))
        else:
            content[item["name"]] = raw
    signed: dict[str, dict[int, str]] = {}
    if _POINTS in content:
        try:
            count, head, signed = _points(content[_POINTS], host)
            _need(body["checkpoints"] == {"count": count, "head": head})
        except (_Bad, GefiModelError, TypeError):
            found.append(Finding("checkpoints", _POINTS))
    for item in body["chains"]:
        chain = item["chain"]
        raw = content.get(f"chain-{chain}.jsonl")
        if raw is None:
            continue
        try:
            events = _events(raw, chain)
            _need(len(events) == item["events"] and events[-1] == item["head"])
        except (_Bad, GefiModelError, TypeError):
            found.append(Finding("chain", chain))
            continue
        known = signed.get(chain, {})
        if max(known, default=0) > len(events):
            found.append(Finding("cut", chain))
        elif any(events[seq - 1] != value for seq, value in known.items()):
            found.append(Finding("rewritten", chain))
    listed = {item["chain"] for item in body["chains"]}
    found += [Finding("cut", chain) for chain, known in sorted(signed.items()) if known and chain not in listed]
    return tuple(found)


def main(arguments: list[str]) -> int:
    if len(arguments) != 4 or not _HEX.fullmatch(arguments[2]):
        sys.stderr.write("usage: python -m gefi_model.policy.archive FOLDER KEY_ID PUBLIC_KEY_HEX NOTED_DIGEST\n")
        return 2
    folder, key_id, raw, noted = arguments
    found = check_archive(Path(folder), {key_id: bytes.fromhex(raw)}, noted, OpenSsl())
    report = {"state": "failed" if found else "passed", "problems": [vars(item) for item in found]}
    sys.stdout.write(json.dumps(report) + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
