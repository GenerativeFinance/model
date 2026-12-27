"""Compares a recorded exchange with the documented answer, and says what may be claimed from it."""

from __future__ import annotations

import json
import math
from functools import cache
from importlib import resources
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts import Integration
from gefi_model.errors import ContractError, ReasonCode
from gefi_model.profiles.protocols import shapes
from gefi_model.profiles.protocols.exchange import (
    Claim,
    Operation,
    Outcome,
    ProtocolExchange,
    ProtocolFinding,
    ProtocolReview,
    Step,
    Trusted,
    Verdict,
)
from gefi_model.profiles.protocols.expected import HTTP, Expected, expected, statement_digest

Json = dict[str, Any]

CLAIMS: dict[Verdict, tuple[Claim, ...]] = {
    "contradicted": (),
    "blocked": (),
    "refused_as_documented": (Claim.REFUSED,),
    "simulation_only": (Claim.SIMULATION_RAN,),
    "stub_only": (Claim.STUB_WRITTEN,),
    "conditional_bound_only": (Claim.BOUND_COMPUTED,),
    "numeric_statement_only": (Claim.NUMERIC_VERIFIED,),
}
"""Everything a verdict can support. No verdict supports a privacy, federation or production claim."""

ACCEPTED_AS: dict[Operation, Verdict] = {
    Operation.FL_CLIENT: "simulation_only",
    Operation.FL_ROUND: "simulation_only",
    Operation.ACCOUNT: "conditional_bound_only",
    Operation.PROVE_STUB: "stub_only",
    Operation.VERIFY_NUMERIC: "numeric_statement_only",
}
COHORT = frozenset({Operation.AGGREGATE, Operation.VERIFY_AGGREGATION})
NEEDS_APPROVAL = frozenset({Operation.VERIFY_CLIENT, Operation.VERIFY_AGGREGATION, Operation.VERIFY_NUMERIC})


@cache
def table() -> Json:
    """The cited capability table."""
    loaded: Json = json.loads(resources.files(__package__).joinpath("capabilities.v1.json").read_text("utf-8"))
    return loaded


def _finding(code: str, detail: str) -> ProtocolFinding:
    return ProtocolFinding(code=code, detail=detail)


def _observed(call: ProtocolExchange, body: Any) -> Outcome:
    if call.status in (0, 200):
        return Outcome(kind="accepted", status=call.status)
    code: Any = None
    if call.operation in HTTP:
        if isinstance(body, dict):
            error = body.get("error", body.get("code"))
            code = error.get("code") if isinstance(error, dict) else error
    else:
        refusals = table()["operations"][call.operation]["refusals"]
        last = call.log.strip().rpartition("\n")[2]
        code = next((item["code"] for item in refusals if item["marker"] in last), None)
    known = {item["code"] for item in table()["operations"][call.operation]["refusals"]}
    return Outcome(kind="refused", status=call.status, code=code if code in known else None)


def _trust(call: ProtocolExchange, body: Any) -> list[ProtocolFinding]:
    """Checks against the authority's facts. The pinned components do not make most of these themselves."""
    trusted: Trusted = call.trusted
    body = body if isinstance(body, dict) else {}
    found = []
    named = body.get("expected")
    application = named.get("application") if isinstance(named, dict) else None
    application = application if isinstance(application, dict) else {}
    round_id = body.get("round_id", body.get("roundId", application.get("roundId")))
    if None not in (round_id, trusted.round_id) and round_id != trusted.round_id:
        found.append(_finding("round_mismatch", "The request names another round than the authority does."))
    if isinstance(round_id, str) and shapes.round_wide(round_id) and not shapes.round_v1(round_id):
        found.append(
            _finding(
                "round_identifier_not_portable", "A dot or colon passes here, but the verifier contracts refuse it."
            )
        )
    participant = body.get("participant_id")
    if participant is not None and trusted.participants and participant not in trusted.participants:
        found.append(_finding("participant_out_of_scope", "The participant is not on the authority's roster."))
    model = body.get("model_version_hash", body.get("modelVersionHash", body.get("model_hash")))
    if None not in (model, trusted.model_version_hash) and model != trusted.model_version_hash:
        found.append(_finding("model_version_mismatch", "The request names another model version."))
    if call.operation in COHORT:
        minimum, policy = body.get("min_cohort_size", body.get("minCohortSize")), trusted.cohort_policy
        updates = body.get("masked_updates_hex")
        size = body.get("cohortSize", len(updates) if isinstance(updates, list) else None)
        if policy is None:
            found.append(_finding("cohort_policy_unknown", "A minimum in the request is not a policy."))
        elif any(type(value) is int and value < policy.minimum for value in (minimum, size)):
            found.append(_finding("cohort_below_policy", "The cohort or its stated minimum is below the policy."))
    if call.operation in NEEDS_APPROVAL and call.trusted.admission is None:
        found.append(_finding("approval_missing", "No independent record says that this request was admitted."))
    return found


def gaussian_bounds(sigmas: list[float], delta: float, orders: list[float]) -> tuple[float, float]:
    """Exact epsilon of the composed Gaussian release, and the classical RDP bound. A sound result lies between."""
    if not sigmas:
        return 0.0, 0.0
    mu = math.sqrt(sum(sigma**-2 for sigma in sigmas))

    def excess(epsilon: float) -> float:
        tail = math.erfc((mu / 2 + epsilon / mu) / math.sqrt(2)) / 2
        return math.erfc((epsilon / mu - mu / 2) / math.sqrt(2)) / 2 - math.exp(epsilon) * tail - delta

    low, high = 0.0, 1.0
    while high < 512 and excess(high) > 0:
        high *= 2
    for _ in range(100):
        middle = (low + high) / 2
        low, high = (middle, high) if excess(middle) > 0 else (low, middle)
    return high, min(order * mu * mu / 2 - math.log(delta) / (order - 1) for order in orders)


def _accounting_holds(asked: Json, body: Json) -> bool:
    unique = {item["exposure_id"]: item for item in asked["exposures"]}
    sigmas = [float(item["policy"]["noise_multiplier"]) for item in unique.values()]
    delta, epsilon = float(asked["delta"]), body.get("epsilon")
    low, high = gaussian_bounds(sigmas, delta, [float(order) for order in body.get("orders", [])] or [2.0])
    return (
        type(epsilon) is not bool
        and epsilon is not None
        and low - 1e-9 <= float(epsilon) <= high + 1e-9
        and body.get("exposure_count") == len(unique)
        and body.get("duplicate_deliveries") == len(asked["exposures"]) - len(unique)
        and body.get("protected_scope_id") == asked["protected_scope_id"]
        and float(body.get("delta", -1)) == delta
    )


def _accepted(call: ProtocolExchange, asked: Any, body: Any) -> list[ProtocolFinding]:
    """Reasons not to believe a success that the documentation allows."""
    if not isinstance(body, dict):
        return [_finding("response_unreadable", "A success needs a JSON object.")]
    labels: Json = table()["operations"][call.operation]["labels"]
    found = [
        _finding("assurance_label_altered", f"{name} must be {json.dumps(value)} in this mode.")
        for name, value in labels.items()
        if type(body.get(name)) is not type(value) or body[name] != value
    ]
    if call.operation is Operation.FL_ROUND:
        privacy = body.get("privacy")
        if not isinstance(privacy, dict) or privacy.get("epsilon_spent", 0) is not None:
            found.append(_finding("privacy_spend_reported", "A simulation has no accountant, so it has no epsilon."))
        if body.get("num_clients") != asked.get("num_clients", 3):
            found.append(_finding("response_not_bound", "The response reports another cohort than was asked for."))
    if call.operation is Operation.ACCOUNT and not _accounting_holds(asked, body):
        found.append(_finding("privacy_bound_implausible", "Epsilon, delta or counts disagree with the history."))
    if call.operation is Operation.VERIFY_NUMERIC:
        named = asked["expected"]
        bound = {
            "requestId": asked["requestId"], "proofDigest": named["proofArtifact"]["sha256"],
            "statementDigest": named["statementDigest"], "key": named["key"],
        }  # fmt: skip
        if any(body.get(name) != value for name, value in bound.items()):
            found.append(_finding("response_not_bound", "The result names another request, proof, statement or key."))
        true = shapes.reference_output(asked["statement"]) == int(asked["statement"]["output"])
        if not true and body.get("verified") is True:
            found.append(_finding("numeric_output_wrong", "Exact arithmetic gives another output than the statement."))
    return found


def _affirms(body: Any) -> bool:
    names = ("verified", "ok", "proof_verified", "private_aggregation", "productionReady")
    return isinstance(body, dict) and any(body.get(name) is True for name in names)


def review(call: ProtocolExchange) -> ProtocolReview:
    """A strange answer is a finding. Only arguments that a command could not have received are an error."""
    asked, body = shapes.parse(call.request), shapes.parse(call.response)
    try:
        wanted: Expected = expected(call)
    except (KeyError, TypeError, AttributeError):
        raise ContractError(ReasonCode.INVALID_JSON, "arguments do not fit the operation") from None
    seen = _observed(call, body)
    trust = _trust(call, asked)
    problems: list[ProtocolFinding] = []
    rejected = isinstance(body, dict) and body.get("verified") is False and seen.status == wanted.status == 200
    if wanted.code is not None and seen.kind == "accepted":
        problems.append(_finding("affirmative_without_backend", f"Documented answer: {wanted.status} {wanted.code}."))
    elif wanted.code is not None and (seen.status, seen.code) != (wanted.status, wanted.code):
        problems.append(_finding("refusal_mismatch", f"Documented answer: {wanted.status} {wanted.code}."))
    if seen.kind == "refused" and _affirms(body):
        problems.append(_finding("affirmative_in_refusal", "The body of a refusal claims success."))
    if seen.kind == "refused" and call.operation not in HTTP and call.response.strip():
        problems.append(_finding("output_despite_refusal", "A refused command wrote a result."))
    if wanted.code is None and seen.kind == "accepted" and not rejected:
        problems += _accepted(call, asked, body)

    verdict: Verdict
    if problems:
        verdict = "contradicted"
    elif wanted.code is not None or rejected:
        verdict = "refused_as_documented"
    elif seen.kind == "refused" or trust or call.operation not in ACCEPTED_AS:
        verdict = "blocked"
    else:
        verdict = ACCEPTED_AS[call.operation]
    supported = CLAIMS[verdict]
    excess = [claim for claim in call.claims if claim not in supported]
    claims = [_finding("claim_not_supported", f"{claim}: the verdict is {verdict}.") for claim in excess]
    row = table()["operations"][call.operation]
    return ProtocolReview(
        exchange_id=call.exchange_id,
        exchange_digest=call.digest(),
        table_digest=digest(table()),
        verdict=verdict,
        expected=Outcome(kind="refused" if wanted.code else "accepted", status=wanted.status, code=wanted.code),
        observed=seen,
        path=_path(call, wanted, seen, trust, problems, excess),
        findings=(*problems, *trust, *claims),
        supported_claims=supported,
        not_established=tuple(row["not_established"]),
        citations=tuple(row["cites"]),
        # A stand-in played the admission service for every numeric proof.
        integration=Integration.MOCK
        if call.origin == "synthetic" or call.operation is Operation.VERIFY_NUMERIC
        else Integration.INTEGRATED,
    )


def _path(
    call: ProtocolExchange,
    wanted: Expected,
    seen: Outcome,
    trust: list[ProtocolFinding],
    problems: list[ProtocolFinding],
    excess: list[Claim],
) -> tuple[Step, ...]:
    """The way from the schema to the observed answer. A component stops at its first refusal; the review goes on."""
    refusals = {item["code"]: item["when"] for item in table()["operations"][call.operation]["refusals"]}
    steps, stopped = [], False
    for stage in ("contract", "mode", "trust", "backend"):
        if wanted.code is not None and wanted.stage == stage:
            steps.append(Step(stage=stage, result="refused", reason=wanted.code, detail=refusals[wanted.code]))
            stopped = True
        elif stage == "trust" and trust:
            unknown = all(item.code in ("cohort_policy_unknown", "approval_missing") for item in trust)
            detail = "Found by this review, not by the component: " + ", ".join(item.code for item in trust)
            steps.append(
                Step(stage=stage, result="missing" if unknown else "failed", reason=trust[0].code, detail=detail)
            )
        elif stopped:
            steps.append(Step(stage=stage, result="not_reached", detail="The component had already refused."))
        else:
            steps.append(Step(stage=stage, result="passed", detail="Nothing here refuses the request."))
    said = f"{seen.kind} with {seen.status}" + (f" {seen.code}" if seen.code else "")
    steps.append(
        Step(
            stage="response",
            result="failed" if problems else "passed",
            reason=problems[0].code if problems else None,
            detail=f"Observed: {said}.",
        )
    )
    steps.append(
        Step(
            stage="claims",
            result="failed" if excess else "passed",
            reason="claim_not_supported" if excess else None,
            detail="Unsupported: " + ", ".join(excess) if excess else "No claim goes beyond the verdict.",
        )
    )
    return tuple(steps)


__all__ = ["CLAIMS", "review", "statement_digest", "table"]
