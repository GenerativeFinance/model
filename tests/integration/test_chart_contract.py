"""Public practice fixtures for the four chart wire contracts and their evidence boundary. integration: mock."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from importlib import resources
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.cli import main
from gefi_model.contracts import ContractRegistry
from gefi_model.contracts.chart import ChartEvidence, ChartQuestion, ChartView
from gefi_model.contracts.chart_explanation import ChartExplanation, ProbabilisticEstimate
from gefi_model.controller.chart import (
    VerifiedChart,
    forecast_subject,
    verify_chart,
    verify_response,
    verify_specialist_origin,
)
from gefi_model.controller.specialist_run import STEPS, SpecialistRun
from gefi_model.errors import ContractError
from gefi_model.evaluation.answers import judge
from gefi_model.plugins.specialist_rehearsal import CHART_CONTRACTS, example, fixture
from gefi_model.plugins.specialist_rehearsal import PLUGIN as SPECIALIST_PLUGIN

Json = dict[str, Any]
REGISTRY = ContractRegistry(CHART_CONTRACTS)
MODELS = {
    "gf-m04": "eba6b02a7eacddb8a5ed5144afb690f7bc5e5152060df1e22b50c553e2f991b3",
    "gf-m38": "7386e204d84be3767374329381e6e9b85a4ee9f6a9a4c7da6f906410a196f88d",
}
NOW = "2026-03-01T00:00:00Z"


def load(model: str = "gf-m04") -> Json:
    path = resources.files("gefi_model.controller").joinpath("fixtures", f"chart-{model}.json")
    value: Json = strict_loads(path.read_bytes())
    return value


@dataclass(frozen=True)
class Sample:
    question: ChartQuestion
    view: ChartView
    evidence: ChartEvidence
    explanation: ChartExplanation
    trusted: VerifiedChart

    def check(self, now: str = NOW) -> None:
        verify_chart(self.question, self.view, self.evidence, self.explanation, verified=self.trusted, now=now)


def sample(bundle: Json, *, rebind: bool = False) -> Sample:
    # Negative fixtures can deliberately get refreshed digests so semantic checks must still reject them.
    view = ChartView.model_validate_json(canonical_bytes(bundle["view"]))
    if rebind:
        bundle["question"]["view"]["digest"] = bundle["evidence"]["view_digest"] = view.digest()
        bundle["explanation"]["question_digest"] = digest(bundle["question"])
    question = ChartQuestion.model_validate_json(canonical_bytes(bundle["question"]))
    evidence = ChartEvidence.model_validate_json(canonical_bytes(bundle["evidence"]))
    answer = ChartExplanation.model_validate_json(canonical_bytes(bundle["explanation"]))
    verified = VerifiedChart(view.scope, view.digest(), evidence.digest(), frozenset(bundle["calculation_subjects"]))
    return Sample(question, view, evidence, answer, verified)


@pytest.mark.parametrize("model", MODELS)
def test_installed_fixture_and_generated_schemas(model: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["chart-fixture", model]) == 0
    bundle = json.loads(capsys.readouterr().out)
    assert digest(bundle) == MODELS[model]
    sample(bundle).check()
    for part in ("view", "question", "evidence", "explanation"):
        raw = canonical_bytes(bundle[part])
        stored = REGISTRY.parse(raw)
        assert stored.canonical() == raw
        schema = REGISTRY.json_schema(stored.CONTRACT)
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(bundle[part])
    assert bundle["question"]["scope"]["integration"] == "mock"
    assert bundle["explanation"]["qualifies"] == "nothing"


@pytest.mark.parametrize("value", [True, 1, 0.1, "NaN", "1/0", "1/01", "1e1000", "0.10\n", "1" * 97])
def test_wire_rejects_non_exact_values(value: object) -> None:
    view = load()["view"]
    view["rows"][0]["values"][0] = value
    with pytest.raises(ContractError):
        REGISTRY.parse_value(view)


@pytest.mark.parametrize("value", ["0.10", "1e-17", "31/470"])
def test_wire_preserves_exact_text_and_null(value: str) -> None:
    view = load()["view"]
    view["rows"][0]["values"][0] = value
    assert REGISTRY.parse_value(view).to_wire()["rows"][0]["values"][0] == value
    assert REGISTRY.parse_value(view).to_wire()["rows"][1]["values"][1] is None


def test_categories_and_ordered_row_subset() -> None:
    fixture_view = load()["view"]
    fixture_view["axis"] = {"kind": "ordinal", "labels": ["low", "base", "high"]}
    fixture_view["rows"] = [
        {"axis": "low", "values": ["1/2", None]},
        {"axis": "high", "values": ["1", "3e-1"]},
    ]
    fixture_view["row_range"] = {"start": 29, "stop": 31}
    assert REGISTRY.parse_value(fixture_view).to_wire() == fixture_view
    fixture_view["rows"].reverse()
    with pytest.raises(ContractError, match="ordered chart rows"):
        REGISTRY.parse_value(fixture_view)
    fixture_view["axis"]["kind"] = "category"
    assert REGISTRY.parse_value(fixture_view).to_wire() == fixture_view


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("hidden", "chart_selection_invalid"),
        ("different_series", "chart_citation_invalid"),
        ("invented_evidence", "chart_citation_invalid"),
        ("wrong_rows", "chart_citation_invalid"),
        ("different_source", "chart_source_mismatch"),
        ("future_source", "chart_future_evidence"),
        ("missing_value", "chart_missing_observation"),
        ("missing_unit", "chart_units_missing"),
        ("changed_unit", "chart_units_mismatch"),
        ("changed_spelling", "chart_observation_changed"),
        ("wrong_calculation", "chart_calculation_changed"),
        ("unsigned_calculation", "chart_calculation_unverified"),
        ("wrong_alternative", "chart_alternative_invalid"),
    ],
)
def test_semantic_refusals_even_with_fresh_document_digests(case: str, reason: str) -> None:
    bundle = load()
    claims = bundle["explanation"]["outcome"]["claims"]
    cells = claims[0]["support"]
    if case == "hidden":
        bundle["question"]["series"] = ["reference"]
    elif case == "different_series":
        cells[0]["cell"]["series"] = "reference"
    elif case == "invented_evidence":
        cells[0]["evidence_id"] = "fabricated.1"
    elif case == "wrong_rows":
        bundle["question"]["rows"]["stop"] = 8
    elif case == "different_source":
        bundle["evidence"]["records"][0]["source"]["digest"] = "f" * 64
    elif case == "future_source":
        bundle["evidence"]["records"][0]["known_at"] = "2026-03-02T00:00:00Z"
    elif case == "missing_value":
        bundle["view"]["rows"][1]["values"][0] = None
    elif case == "missing_unit":
        bundle["view"]["series"][0]["unit"] = None
    elif case == "changed_unit":
        claims[0]["quantity"]["unit"]["code"] = "ratio"
    elif case == "changed_spelling":
        claims[0]["quantity"]["value"] = "420.75"
    elif case == "wrong_calculation":
        claims[1]["quantity"]["value"] = "10.74"
    elif case == "unsigned_calculation":
        claims[1]["receipt_digest"] = "a" * 64
    elif case == "wrong_alternative":
        claims[3]["alternative_to"] = "spread"
    joined = sample(bundle, rebind=True)
    with pytest.raises(ContractError) as error:
        joined.check()
    assert error.value.code == reason


@pytest.mark.parametrize(
    "change",
    [
        {"tenant": "foreign"},
        {"principal": "foreign"},
        {"purpose": "other-use"},
        {"authority_revision": "a" * 64},
        {"dataset": {"id": "other", "digest": "a" * 64}},
        {"model": {"id": "GF-M04", "version": "fixture-2", "register_digest": "a" * 64}},
        {"product_sha": "b" * 40},
    ],
)
def test_new_candidate_digests_do_not_change_trusted_scope(change: Json) -> None:
    trusted = sample(load()).trusted
    bundle = load()
    for part in ("view", "question", "evidence", "explanation"):
        bundle[part]["scope"].update(change)
    signed = sample(bundle, rebind=True)
    with pytest.raises(ContractError, match="chart_scope_mismatch"):
        replace(signed, trusted=trusted).check()


def test_explanation_denies_effects_and_can_refuse_without_reading_data() -> None:
    bundle = load()
    trusted = sample(bundle)
    for response in (
        {"status": "refused", "reason": "scope_denied"},
        {"status": "refused", "reason": "unsupported_task"},
        {"status": "clarify", "reason": "ambiguous_series"},
        {"status": "clarify", "reason": "missing_units"},
    ):
        bundle["explanation"]["outcome"] = response
        parsed = REGISTRY.parse_value(bundle["explanation"])
        assert isinstance(parsed, ChartExplanation)
        verify_response(trusted.question, parsed)
    for field in ("orders", "tool_calls", "approval", "authorizes"):
        with pytest.raises(ContractError, match="unknown_field"):
            REGISTRY.parse_value({**bundle["explanation"], field: []})
    with pytest.raises(ContractError):
        REGISTRY.parse_value({**bundle["explanation"], "qualifies": "production"})
    with pytest.raises(ContractError):
        REGISTRY.parse_value({**bundle["question"], "contract": "gefi.model.chart-question.v2"})


def test_forecast_needs_a_current_independent_review_for_the_exact_subject() -> None:
    bundle = load("gf-m38")
    bundle["question"]["intent"] = "forecast"
    claim = bundle["explanation"]["outcome"]["claims"][0]
    bundle["explanation"]["outcome"]["claims"] = [claim]
    claim.update(
        kind="probabilistic",
        target_date="2026-04-01",
        lower="50000",
        upper="100000",
        coverage="19/20",
        review={
            "evaluation_digest": "a" * 64,
            "subject_digest": "b" * 64,
            "reviewed_at": NOW,
            "expires_at": "2026-03-02T00:00:00Z",
        },
    )
    found = sample(bundle, rebind=True)
    assert found.explanation.outcome.status == "answered"
    parsed = found.explanation.outcome.claims[0]
    assert isinstance(parsed, ProbabilisticEstimate)
    claim["review"]["subject_digest"] = forecast_subject(found.question, found.trusted.evidence_digest, parsed)
    found = sample(bundle, rebind=True)
    with pytest.raises(ContractError, match="chart_forecast_unreviewed"):
        found.check()
    authority = replace(found.trusted, forecast_reviews=frozenset({digest(claim["review"])}))
    replace(found, trusted=authority).check()
    with pytest.raises(ContractError, match="chart_forecast_unreviewed"):
        replace(found, trusted=authority).check("2026-03-02T00:00:00Z")
    bundle["evidence"]["records"][0]["cells"][1]["locator"] = "another/location"
    relocated = sample(bundle, rebind=True)
    with pytest.raises(ContractError, match="chart_forecast_unreviewed"):
        replace(relocated, trusted=replace(authority, evidence_digest=relocated.evidence.digest())).check()
    bundle["evidence"] = found.evidence.to_wire()
    claim["upper"] = "90000"
    changed = sample(bundle, rebind=True)
    with pytest.raises(ContractError, match="chart_forecast_unreviewed"):
        replace(changed, trusted=authority).check()


def test_scenario_is_neither_a_real_observation_nor_interchangeable() -> None:
    bundle = load("gf-m38")
    scenario = bundle["explanation"]["outcome"]["claims"][1]
    scenario["scenario"] = "another-scenario"
    with pytest.raises(ContractError, match="chart_scenario_mismatch"):
        sample(bundle, rebind=True).check()
    scenario.update(kind="observed")
    del scenario["assumptions"], scenario["scenario"]
    with pytest.raises(ContractError, match="chart_claim_kind_mismatch"):
        sample(bundle, rebind=True).check()


def test_v1_specialist_cli_run_link_and_exact_answer_compatibility() -> None:
    task = example(fixture(), "chart-link-fixture")
    run = SpecialistRun.model_validate_json(
        canonical_bytes(
            {
                "run_key": task.run_key,
                "task_digest": task.digest(),
                "scope": task.scope.to_wire(),
                "product_sha": task.product_sha,
                "steps": [{"step": step, "state": "held"} for step in STEPS],
                "consumed": {},
                "outcome": "explained",
                "delivered": "c" * 64,
                "integration": "mock",
            }
        )
    )
    assert SpecialistRun in SPECIALIST_PLUGIN.contracts
    view = sample(load("gf-m38")).view
    scope = task.scope
    bound = view.to_wire()
    bound["origin"] = {"kind": "specialist_run", "id": run.run_key, "digest": run.digest()}
    bound["scope"].update(
        tenant=scope.tenant,
        principal=scope.principal,
        purpose=scope.purpose,
        as_of=scope.as_of,
        product_sha=task.product_sha,
        model={"id": scope.model_id, "version": scope.model_version, "register_digest": "d" * 64},
    )
    restored = ChartView.model_validate_json(canonical_bytes(bound))
    verify_specialist_origin(restored, task, run)
    with pytest.raises(ContractError, match="chart_run_mismatch"):
        verify_specialist_origin(restored, task, run.model_copy(update={"delivered": "e" * 64}))

    amount = load("gf-m38")["explanation"]["outcome"]["claims"][0]["quantity"]
    expected = {
        "type": "amount",
        "minor": amount["value"],
        "currency": amount["unit"]["currency"],
        "minor_digits": amount["unit"]["minor_digits"],
        "period": {"as_of": "2026-02-01"},
    }
    form = {k: v for k, v in expected.items() if k != "minor"}
    assert judge(form, expected, expected) == "right"
    assert judge(form, expected, {**expected, "minor": "85001"}) == "wrong_value"
    assert judge(form, expected, {**expected, "currency": "EUR"}) == "wrong_currency"
    assert judge(form, expected, {**expected, "period": {"as_of": "2026-02-02"}}) == "wrong_period"
    exact_fraction = {"type": "json", "value": load()["explanation"]["outcome"]["claims"][0]["quantity"]}
    assert judge({"type": "json"}, exact_fraction, exact_fraction) == "right"
    assert judge({"type": "json"}, exact_fraction, {"type": "json", "value": True}) == "wrong_value"


def test_future_actual_and_out_of_contract_row_bound() -> None:
    bundle = load("gf-m38")
    bundle["view"]["rows"][1]["axis"] = "2026-03-02"
    bundle["view"]["rows"][2]["axis"] = "2026-04-02"
    with pytest.raises(ContractError, match="chart_future_observation"):
        sample(bundle, rebind=True).check()
    bundle["view"]["row_range"]["stop"] = 401
    with pytest.raises(ContractError, match="row range"):
        REGISTRY.parse_value(bundle["view"])


def test_refuses_synthetic_relabeling_and_floating_model_version() -> None:
    bundle = load("gf-m38")
    with pytest.raises(ContractError, match="marked mock"):
        REGISTRY.parse_value(
            {
                **bundle["question"],
                "scope": {**bundle["question"]["scope"], "integration": "integrated"},
            }
        )
    bundle["question"]["scope"]["model"]["version"] = "latest"
    with pytest.raises(ContractError, match="must be pinned"):
        REGISTRY.parse_value(bundle["question"])
