"""What each pinned component documents that it answers to a request. Nothing here contacts a component."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from gefi_model.profiles.protocols import shapes
from gefi_model.profiles.protocols.exchange import Operation, ProtocolExchange

Stage = Literal["contract", "mode", "trust", "backend"]


@dataclass(frozen=True)
class Expected:
    """`stage` is where a refusal comes from. An accepted call has no code."""

    status: int
    code: str | None = None
    stage: Stage = "backend"


ACCEPTED = Expected(0)
ACCOUNTANT = "gefi.central-gaussian.zero-out.v1"


def _fl_client(call: ProtocolExchange, args: dict[str, Any]) -> Expected:
    if args.get("simulation") is not True:
        return Expected(2, "participant_local_adapter_unavailable", "mode")
    if not shapes.text(r"[A-Za-z0-9._:-]{1,128}")(args.get("participant_id")):
        return Expected(2, "invalid_participant_id", "contract")
    if not shapes.digest_(args.get("model_version_hash", "0" * 64)):
        return Expected(2, "invalid_model_version_hash", "contract")
    if not shapes.whole(0, 2**32 - 1)(args.get("seed", 0)):
        return Expected(2, "invalid_simulation_seed", "contract")
    return ACCEPTED


def _fl_round(call: ProtocolExchange, args: dict[str, Any]) -> Expected:
    if args.get("simulation") is not True:
        return Expected(1, "participant_local_federation_unavailable", "mode")
    clients, minimum = args.get("num_clients", 3), args.get("min_cohort", 3)
    if type(clients) is not int or type(minimum) is not int or not 1 <= minimum <= clients <= 64:
        return Expected(1, "invalid_cohort_bounds", "contract")
    if type(args.get("seed", 42)) is not int or not 0 <= args.get("seed", 42) <= 2**32 - 1:
        return Expected(1, "invalid_simulation_seed", "contract")
    return ACCEPTED


def _account(call: ProtocolExchange, args: dict[str, Any]) -> Expected:
    seen: dict[str, Any] = {}
    for item in args.get("exposures", []):
        policy = item["policy"]
        for wrong, code in (
            (policy.get("profile", ACCOUNTANT) != ACCOUNTANT, "unsupported_mechanism_profile"),
            (policy.get("adjacency", "zero_out_one_participant_slot") != "zero_out_one_participant_slot",
             "unsupported_adjacency"),
            (policy.get("sampling_rate", 1) != 1, "unsupported_sampling_rate"),
        ):  # fmt: skip
            if wrong:
                return Expected(1, code, "contract")
    for item in args.get("exposures", []):
        if item["protected_scope_id"] != args.get("protected_scope_id"):
            return Expected(1, "mixed_protected_scopes", "trust")
        if seen.setdefault(item["exposure_id"], item) != item:
            return Expected(1, "exposure_identity_reused", "trust")
    return ACCEPTED


def _release(call: ProtocolExchange, args: dict[str, Any]) -> Expected:
    return Expected(1, "production_release_unavailable")


def _mask(call: ProtocolExchange, args: Any) -> Expected:
    return Expected(410, "participant_local_masking_required", "mode")


def _aggregate(call: ProtocolExchange, _: Any) -> Expected:
    body = shapes.parse(call.request, unique=True)
    if len(call.request.encode()) > 64 * 1024:
        return Expected(413, "payload_too_large", "contract")
    kinds = {"round_id": str, "model_version_hash": str, "masked_updates_hex": list, "min_cohort_size": int}
    if (
        not isinstance(body, dict)
        or body.keys() != kinds.keys()
        or any(type(body[name]) is not kind for name, kind in kinds.items())
        or body["min_cohort_size"] < 0
        or any(type(update) is not str for update in body["masked_updates_hex"])
    ):
        return Expected(422, "invalid_payload", "contract")
    updates, minimum = body["masked_updates_hex"], body["min_cohort_size"]
    code = None
    if not shapes.round_wide(body["round_id"]):
        code = "invalid_round_id"
    elif not shapes.digest_(body["model_version_hash"]):
        code = "invalid_model_version_hash"
    elif not 1 <= minimum <= 64 or not 1 <= len(updates) <= 64:
        code = "invalid_cohort_bounds"
    else:
        for update in updates:
            if not update or len(update) % 2 or len(update) > 8192:
                code = "invalid_update_size"
            elif not shapes.text(r"[0-9a-fA-F]+")(update):
                code = "invalid_update_encoding"
            elif len(update) != len(updates[0]):
                code = "dimension_mismatch"
            if code:
                break
        else:
            code = "cohort_too_small" if len(updates) < minimum else None
    if code:
        return Expected(422, code, "contract")
    return Expected(503, "authorized_numerical_aggregation_unavailable")


def _prove_stub(call: ProtocolExchange, args: dict[str, Any]) -> Expected:
    if args.get("simulation") is not True:
        return Expected(2, "genuine_proof_unavailable", "mode")
    commitment = args.get("aggregate_commitment", args.get("update_commitment"))
    if not shapes.digest_(args.get("model_hash")) or not shapes.digest_(commitment):
        return Expected(2, "expected_64_lowercase_hex", "contract")
    if "cohort_size" in args and not shapes.whole(1, 64)(args["cohort_size"]):
        return Expected(2, "invalid_simulation_cohort", "contract")
    if "round_id" in args and not shapes.round_wide(args["round_id"]):
        return Expected(2, "invalid_simulation_round_id", "contract")
    return ACCEPTED


FIXTURE = {
    "relation": shapes.RELATION, "features": 1, "clients": 3, "scale": 16, "optimizer": "one_sgd_step", "steps": 1
}  # fmt: skip


def _prove_fixture(call: ProtocolExchange, args: dict[str, Any]) -> Expected:
    if FIXTURE | args != FIXTURE:
        return Expected(2, "unsupported_relation", "contract")
    return ACCEPTED if call.mode == "research" else Expected(2, "native_backend_unavailable")


def _verify_v1(shape: shapes.Check) -> Callable[[ProtocolExchange, Any], Expected]:
    def verify(call: ProtocolExchange, body: Any) -> Expected:
        if len(call.request.encode()) > 16 * 1024:
            return Expected(422, "invalid_payload", "contract")
        if isinstance(body, dict) and body.get("schemaVersion", shapes.V1) != shapes.V1:
            return Expected(422, "unsupported_version", "contract")
        return Expected(503, "internal_error") if shape(body) else Expected(422, "invalid_payload", "contract")

    return verify


def _verify_numeric(call: ProtocolExchange, body: Any) -> Expected:
    if not shapes.numeric_request(body):
        relation = body.get("relation") if isinstance(body, dict) else None
        if isinstance(relation, str) and relation != shapes.RELATION:
            return Expected(503, "unsupported_relation", "contract")
        return Expected(422, "validation_failed", "contract")
    if call.mode != "research":
        return Expected(503, "backend_unavailable")
    admission = shapes.parse(call.trusted.admission or "null")
    if not isinstance(admission, dict):
        return Expected(401, "unauthorized", "trust")
    expected = body["expected"]
    if body["requestId"] != admission.get("requestId") or expected != admission.get("expected"):
        return Expected(422, "context_mismatch", "trust")
    if admission.get("activeKey") is None:
        return Expected(503, "key_context_unavailable", "trust")
    if admission["activeKey"] != expected["key"]:
        return Expected(422, "key_mismatch", "trust")
    if hashlib.sha256(base64.b64decode(body["proof"]["bytes"])).hexdigest() != expected["proofArtifact"]["sha256"]:
        return Expected(422, "artifact_mismatch", "contract")
    if statement_digest(body["statement"]) != expected["statementDigest"]:
        return Expected(422, "statement_mismatch", "contract")
    return Expected(200)


def statement_digest(statement: dict[str, Any]) -> str:
    return hashlib.sha256(b"gefi/statement/v1\0" + shapes.statement_bytes(statement)).hexdigest()


RULES: dict[Operation, Callable[[ProtocolExchange, Any], Expected]] = {
    Operation.FL_CLIENT: _fl_client,
    Operation.FL_ROUND: _fl_round,
    Operation.ACCOUNT: _account,
    Operation.RELEASE: _release,
    Operation.MASK: _mask,
    Operation.AGGREGATE: _aggregate,
    Operation.PROVE_STUB: _prove_stub,
    Operation.PROVE_FIXTURE: _prove_fixture,
    Operation.VERIFY_CLIENT: _verify_v1(shapes.client_request),
    Operation.VERIFY_AGGREGATION: _verify_v1(shapes.aggregation_request),
    Operation.VERIFY_NUMERIC: _verify_numeric,
}
HTTP = frozenset(
    {
        Operation.MASK, Operation.AGGREGATE, Operation.VERIFY_CLIENT, Operation.VERIFY_AGGREGATION,
        Operation.VERIFY_NUMERIC,
    }
)  # fmt: skip


def expected(call: ProtocolExchange) -> Expected:
    return RULES[call.operation](call, shapes.parse(call.request))
