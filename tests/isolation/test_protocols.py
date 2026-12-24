"""The protocol review profile against recorded answers of the real components and altered copies of them."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from gefi_model.contracts import Integration
from gefi_model.errors import ContractError
from gefi_model.profiles.protocols import shapes
from gefi_model.profiles.protocols.exchange import Claim, Operation, ProtocolExchange, ProtocolReview
from gefi_model.profiles.protocols.expected import RULES
from gefi_model.profiles.protocols.review import ACCEPTED_AS, CLAIMS, review, table

Json = dict[str, Any]
FOLDER = Path(__file__).resolve().parents[2] / "cases" / "federation"
CASES: list[Json] = json.loads((FOLDER / "cases.v1.json").read_text())["cases"]
CLONE = os.environ.get("GEFI_MODEL_PRODUCT_REPO") or None
NEVER = {
    Claim.CLIENT_UPDATE_PROVEN,
    Claim.AGGREGATION_PROVEN,
    Claim.PRIVATE_FEDERATION,
    Claim.SECURE_AGGREGATION,
    Claim.DIFFERENTIAL_PRIVACY,
    Claim.PRODUCTION_READY,
}


def exchange(case: Json) -> ProtocolExchange:
    data: Json = json.loads((FOLDER / "captured" / f"{case['base']}.json").read_text())
    altered = case.keys() - {"id", "base", "verdict", "findings"}
    if altered:
        data |= {"origin": "synthetic", "exchange_id": case["id"]}
    for key in ("status", "response", "log", "mode", "claims"):
        data[key] = case.get(key, data[key])
    if "trusted" in case:
        blank: Json = {"round_id": None, "participants": [], "model_version_hash": None, "cohort_policy": None}
        data["trusted"] = blank | {"admission": None} | case["trusted"]
    data["trusted"] |= case.get("trusted_set", {})
    for part in ("request", "response"):
        if f"{part}_set" in case or f"{part}_unset" in case:
            body = json.loads(data[part]) | case.get(f"{part}_set", {})
            data[part] = json.dumps({k: v for k, v in body.items() if k not in case.get(f"{part}_unset", [])})
    return ProtocolExchange.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case(case: Json) -> None:
    call = exchange(case)
    result = review(call)
    assert (result.verdict, [item.code for item in result.findings]) == (case["verdict"], case["findings"])
    assert not set(result.supported_claims) & NEVER
    assert result.qualifies is False
    real = call.origin == "captured" and call.operation is not Operation.VERIFY_NUMERIC
    assert result.integration is (Integration.INTEGRATED if real else Integration.MOCK)
    assert [step.stage for step in result.path] == ["contract", "mode", "trust", "backend", "response", "claims"]
    assert result.model_dump_json() == review(call).model_dump_json()


def test_every_operation_has_a_rule_a_row_and_a_recorded_answer() -> None:
    operations = table()["operations"]
    assert set(operations) == set(RULES) == set(Operation)
    assert {exchange(case).operation for case in CASES} == set(Operation)
    assert len({case["id"] for case in CASES}) == len(CASES)
    for path in (FOLDER / "captured").iterdir():
        assert any(case["base"] == path.stem for case in CASES)


def test_no_verdict_and_no_operation_can_carry_a_privacy_or_production_claim() -> None:
    assert not {claim for claims in CLAIMS.values() for claim in claims} & NEVER
    assert set(ACCEPTED_AS.values()) <= set(CLAIMS)
    unsupported = {Operation.VERIFY_CLIENT, Operation.VERIFY_AGGREGATION, Operation.AGGREGATE, Operation.MASK}
    assert not unsupported & set(ACCEPTED_AS)


def test_the_path_says_where_the_component_stopped_and_what_it_never_checked() -> None:
    by_id = {case["id"]: case for case in CASES}
    steps = {step.stage: step for step in review(exchange(by_id["wrong-round-aggregate"])).path}
    assert (steps["trust"].result, steps["trust"].reason) == ("failed", "round_mismatch")
    assert "not by the component" in steps["trust"].detail
    assert (steps["backend"].result, steps["backend"].reason) == (
        "refused",
        "authorized_numerical_aggregation_unavailable",
    )
    steps = {step.stage: step for step in review(exchange(by_id["verifier-v2-wrong-round"])).path}
    assert (steps["trust"].result, steps["trust"].reason) == ("refused", "context_mismatch")
    assert steps["backend"].result == "not_reached"
    genuine = review(exchange(by_id["verifier-v2-genuine"])).path
    assert {step.result for step in genuine} == {"passed"}
    steps = {step.stage: step for step in review(exchange(by_id["secagg-valid"])).path}
    assert steps["trust"].result == "missing"


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"round_id": ""}, 422, "invalid_round_id"),
        ({"model_version_hash": "A" * 64}, 422, "invalid_model_version_hash"),
        ({"min_cohort_size": 0}, 422, "invalid_cohort_bounds"),
        ({"min_cohort_size": 65}, 422, "invalid_cohort_bounds"),
        ({"min_cohort_size": -1}, 422, "invalid_payload"),
        ({"min_cohort_size": True}, 422, "invalid_payload"),
        ({"masked_updates_hex": []}, 422, "invalid_cohort_bounds"),
        ({"masked_updates_hex": [1]}, 422, "invalid_payload"),
        ({"masked_updates_hex": ["0"]}, 422, "invalid_update_size"),
        ({"masked_updates_hex": ["zz"]}, 422, "invalid_update_encoding"),
        ({"masked_updates_hex": ["aa" * 4096] * 9}, 413, "payload_too_large"),
    ],
)
def test_aggregation_rules_match_the_upstream_test_cases(body: Json, status: int, code: str) -> None:
    case = {"id": "x", "base": "secagg-valid", "request_set": body, "verdict": "", "findings": []}
    result = review(exchange(case)).expected
    assert (result.status, result.code) == (status, code)


@pytest.mark.parametrize(
    ("base", "args", "code"),
    [
        ("fl-client-simulation", {"model_version_hash": "a"}, "invalid_model_version_hash"),
        ("fl-client-simulation", {"seed": -1}, "invalid_simulation_seed"),
        ("fl-round-simulation", {"num_clients": 65}, "invalid_cohort_bounds"),
        ("fl-round-simulation", {"num_clients": True}, "invalid_cohort_bounds"),
        ("fl-round-simulation", {"seed": 2**32}, "invalid_simulation_seed"),
        ("prover-stub", {"model_hash": "a"}, "expected_64_lowercase_hex"),
        ("prover-stub", {"cohort_size": 65}, "invalid_simulation_cohort"),
        ("prover-stub", {"round_id": "a b"}, "invalid_simulation_round_id"),
        ("accountant-history", {"exposures": [{"policy": {"profile": "other"}}]}, "unsupported_mechanism_profile"),
        ("verifier-v1-client", {"proofUri": "x" * 17000}, "invalid_payload"),
    ],
)
def test_other_documented_refusals(base: str, args: Json, code: str) -> None:
    result = review(exchange({"id": "x", "base": base, "request_set": args, "verdict": "", "findings": []}))
    assert result.expected.code == code
    assert result.verdict == "contradicted", "the recorded answer belongs to another request"


def test_an_oversized_request_is_refused_even_if_it_is_otherwise_valid() -> None:
    call = exchange({"id": "x", "base": "verifier-v1-client", "verdict": "", "findings": []})
    assert review(call).expected.code == "internal_error"
    padded = call.model_copy(update={"request": call.request + " " * 16 * 1024})
    assert review(padded).expected.code == "invalid_payload"


def test_an_empty_history_costs_nothing() -> None:
    case = {"id": "x", "base": "accountant-history", "request_set": {"exposures": []}, "verdict": "", "findings": []}
    answer = {"epsilon": 0, "exposure_count": 0, "duplicate_deliveries": 0}
    assert review(exchange(case | {"response_set": answer})).verdict == "conditional_bound_only"
    assert review(exchange(case | {"response_set": answer | {"epsilon": 1}})).verdict == "contradicted"


def test_a_changed_admission_key_is_expected_to_be_refused() -> None:
    call = exchange({"id": "x", "base": "verifier-v2-genuine", "verdict": "", "findings": []})
    admission = json.loads(call.trusted.admission or "")
    admission["activeKey"]["verifyingKeyDigest"] = "0" * 64
    trusted = call.trusted.model_copy(update={"admission": json.dumps(admission)})
    result = review(call.model_copy(update={"trusted": trusted}))
    assert (result.expected.code, result.verdict) == ("key_mismatch", "contradicted")


def test_a_false_statement_is_caught_by_exact_arithmetic() -> None:
    """A verifier that accepts a wrong sum is broken, whatever its proof says."""
    call = exchange({"id": "x", "base": "verifier-v2-genuine", "verdict": "", "findings": []})
    request, response = json.loads(call.request), json.loads(call.response)
    admission = json.loads(call.trusted.admission or "")
    request["statement"]["output"] = "10"
    encoded = b"gefi/statement/v1\0" + shapes.statement_bytes(request["statement"])
    digest = hashlib.sha256(encoded).hexdigest()
    for item in (request["expected"], admission["expected"], response):
        item["statementDigest"] = digest
    result = review(
        call.model_copy(
            update={
                "request": json.dumps(request),
                "response": json.dumps(response),
                "trusted": call.trusted.model_copy(update={"admission": json.dumps(admission)}),
            }
        )
    )
    assert [item.code for item in result.findings] == ["numeric_output_wrong"]


@pytest.mark.parametrize("request_text", ["[]", "{", "{}"])
def test_unreadable_arguments_are_an_error_not_a_verdict(request_text: str) -> None:
    call = exchange({"id": "x", "base": "accountant-history", "verdict": "", "findings": []})
    if request_text == "{}":
        request_text = '{"exposures": [{}]}'
    with pytest.raises(ContractError):
        review(call.model_copy(update={"request": request_text}))


def test_rounding_is_to_even_at_each_division() -> None:
    """Inputs where rounding halves up, or dividing once at the end, gives another answer."""

    def output(weight: int, *clients: tuple[int, int, int]) -> int:
        rows = [{"x": str(x), "y": str(y), "count": count} for x, y, count in clients]
        return shapes.reference_output({"weight": str(weight), "clients": rows})

    assert output(8, (16, 16, 1), (-8, -16, 2), (24, 8, 1)) == 9
    assert output(8, (1, 0, 1), (1, 0, 1), (1, 0, 1)) == 8
    assert output(0, (8, -1, 1), (8, -1, 1), (8, -1, 1)) == 0
    assert output(0, (16, -2, 1), (16, 2, 1), (16, 6, 2)) == 1


def test_contracts_are_published() -> None:
    from gefi_model.plugins.isolation import PLUGIN

    assert {ProtocolExchange, ProtocolReview} <= set(PLUGIN.contracts)


@pytest.mark.requires_gefi
@pytest.mark.skipif(CLONE is None, reason="GEFI_MODEL_PRODUCT_REPO is not set")
def test_every_citation_holds_at_the_pin() -> None:
    known = table()
    for name, item in known["sources"].items():
        spec = f"{known['commit']}:{item['path']}"

        def git(*args: str) -> str:
            done = subprocess.run(["git", "-C", str(CLONE), *args], capture_output=True, text=True, check=True)
            return done.stdout

        assert git("rev-parse", spec).strip() == item["blob"], name
        assert item["quote"] in git("show", spec).splitlines()[item["line"] - 1], name


@pytest.mark.requires_gefi
@pytest.mark.skipif(CLONE is None, reason="GEFI_MODEL_PRODUCT_REPO is not set")
def test_the_shapes_agree_with_the_pinned_schemas_on_their_own_fixtures() -> None:
    checks = {
        "v1": {"ClientVerifyRequest": shapes.client_request, "AggregationVerifyRequest": shapes.aggregation_request,
               "PublicStatement": shapes.statement},
        "v2": {"Request": shapes.numeric_request},
    }  # fmt: skip
    seen = 0
    for version, by_name in checks.items():
        spec = f"{table()['commit']}:platform/contracts/{version}/fixtures.json"
        text = subprocess.run(
            ["git", "-C", str(CLONE), "show", spec], capture_output=True, text=True, check=True
        ).stdout
        for item in shapes.parse(text):
            if item["schema"] in by_name:
                assert by_name[item["schema"]](item["value"]) == item["valid"], item["name"]
                seen += 1
    assert seen >= 46
