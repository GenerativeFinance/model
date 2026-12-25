"""The wire shapes of the pinned GeFi contracts, written again so that a review needs no product code."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from fractions import Fraction
from typing import Any

V1, V2, RELATION = "gefi.contracts.v1", "gefi.verifier.v2", "fzknum-1.0.0"
UPSTREAM = "1a8192fb1552ae4e124ef305841e81f540079d43"
NUMERIC_CONTRACT = "87d097bb7c7af37def94289290fb53e996fc63094144150bc4b1e7112a8b50c0"

Check = Callable[[Any], bool]


def parse(text: str, *, unique: bool = False) -> Any:
    """JSON with exact fractions. None if it is not JSON. `unique` also refuses a repeated key, as serde does."""

    def once(items: list[tuple[str, Any]]) -> dict[str, Any]:
        if unique and len(dict(items)) != len(items):
            raise ValueError
        return dict(items)

    def refuse(_: str) -> None:
        raise ValueError

    try:
        return json.loads(text, parse_float=Decimal, parse_constant=refuse, object_pairs_hook=once)
    except (ValueError, RecursionError):
        return None


def text(pattern: str) -> Check:
    compiled = re.compile(pattern)
    return lambda value: isinstance(value, str) and compiled.fullmatch(value) is not None


def whole(low: int, high: int) -> Check:
    """JSON has one number type, so 3.0 is a whole number here, as it is to the pinned schema."""
    return lambda value: type(value) in (int, Decimal) and value == value // 1 and low <= value <= high


def equal(expected: object) -> Check:
    return lambda value: type(value) is type(expected) and value == expected


def shape(fields: Mapping[str, Check]) -> Check:
    return lambda value: (
        isinstance(value, dict) and value.keys() == fields.keys() and all(ok(value[k]) for k, ok in fields.items())
    )


digest_ = text(r"[0-9a-f]{64}")
round_v1 = text(r"[A-Za-z0-9_-]{1,128}")
round_wide = text(r"[A-Za-z0-9_.:-]{1,128}")
_uri = text(r"(?:https://|r2://|file:///)[A-Za-z0-9._~:/?#\[\]@!$&()*+,;=%-]{1,2040}")
_input = text(r"0|-?(?:[1-9]|[12][0-9]|3[0-2])")
_u32 = whole(1, 2**32 - 1)


def _three(value: Any) -> bool:
    client = shape({"x": _input, "y": _input, "count": whole(1, 4)})
    return isinstance(value, list) and len(value) == 3 and all(map(client, value))


client_request = shape({"schemaVersion": equal(V1), "publicInputsHash": digest_, "proofUri": _uri})
aggregation_request = shape(
    {
        "schemaVersion": equal(V1), "roundId": round_v1, "aggregateCommitment": digest_, "cohortSize": _u32,
        "minCohortSize": _u32, "modelVersionHash": digest_, "proofUri": _uri,
    }
)  # fmt: skip
statement = shape(
    {
        "schemaVersion": equal(V1), "relation": equal(RELATION), "weight": _input, "clients": _three,
        "output": text(r"0|-?(?:[1-9]|[1-7][0-9]|80)"),
    }
)  # fmt: skip
_root = shape({"kind": equal("root")})
_continuation = shape({"kind": equal("continuation"), "attemptId": round_v1, "artifactDigest": digest_})
_application = shape(
    dict.fromkeys(("tenantId", "projectId", "modelId", "modelVersionId", "roundId"), round_v1)
    | {"rosterDigest": digest_, "policyDigest": digest_, "parent": lambda value: _root(value) or _continuation(value)}
)
_key = shape({"keyContextId": round_v1, "verifyingKeyDigest": digest_, "provingParametersDigest": digest_})
numeric_request = shape(
    {
        "schemaVersion": equal(V2), "requestId": round_v1, "backend": equal("fzkml_groth16"),
        "relation": equal(RELATION),
        "deadlineAt": text(r"\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?Z"),
        "expected": shape(
            {
                "admissionContextId": round_v1, "application": _application, "key": _key,
                "upstreamRevision": equal(UPSTREAM), "numericContractId": equal(RELATION),
                "numericContractDigest": equal(NUMERIC_CONTRACT), "statementDigest": digest_,
                "proofArtifact": shape({"sha256": digest_, "byteLength": lambda value: value == 128}),
            }
        ),
        "statement": statement,
        "proof": shape({"encoding": equal("base64"), "bytes": text(r"[A-Za-z0-9+/]{171}=")}),
    }
)  # fmt: skip


def statement_bytes(value: dict[str, Any]) -> bytes:
    """The 92 canonical bytes: magic, header, weight, three clients and the output, little-endian."""
    out = b"FZKNUM01" + (1).to_bytes(2, "little") + (3).to_bytes(2, "little") + (16).to_bytes(4, "little")

    def signed(number: str) -> bytes:
        return int(number).to_bytes(8, "little", signed=True)

    out += signed(value["weight"])
    for client in value["clients"]:
        out += signed(client["x"]) + signed(client["y"]) + int(client["count"]).to_bytes(4, "little")
    return out + signed(value["output"])


def reference_output(value: dict[str, Any]) -> int:
    """The declared relation in exact arithmetic: scale 16, one step at rate 1/4, ties to even at each division."""
    weight, total, count = int(value["weight"]), 0, 0
    for client in value["clients"]:
        x, y = int(client["x"]), int(client["y"])
        gradient = round(Fraction((round(Fraction(weight * x, 16)) - y) * x, 16))
        total += int(client["count"]) * (weight - round(Fraction(gradient, 4)))
        count += int(client["count"])
    return round(Fraction(total, count))
