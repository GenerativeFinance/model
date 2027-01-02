"""Three arms on the same questions. Every run here is invented, and its outcome is known beforehand."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from typing import Any

import pytest

from gefi_model.cli import main
from gefi_model.evaluation import arms, explanation
from gefi_model.evaluation import arms_examples as ex
from gefi_model.evaluation.canonical import EvalError, canonical_bytes, digest

Json = dict[str, Any]
CASES, LINEAGES, WORLD, WHOLE = ex.material()
PLAN = ex.protocol(CASES, LINEAGES)
ROWS = ex.observe(CASES, WHOLE)
BASE = arms.compare(PLAN, CASES, ROWS, WORLD)


def test_every_declared_outcome_comes_out(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["eval", "arms"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["example"] for r in out["examples"] if r["state"] != "passed"] == []
    assert len(out["examples"]) == 10
    for row in out["examples"]:
        report = row["report"]
        assert (report["qualified"], report["changes_a_route"], report["fallback"]) == (False, False, "tools")
        assert (report["integration"], report["exposed_to_fix"]) == ("mock", True)


def test_order_and_seed_replay() -> None:
    assert arms.compare(PLAN, CASES[::-1], ROWS[::-1], WORLD) == BASE
    assert ex.protocol(CASES[::-1], LINEAGES) == PLAN


def test_each_case_stays_in_every_total() -> None:
    for name, change, _, _ in ex.DECLARED:
        report = arms.compare(PLAN, CASES, change(ROWS, CASES), WORLD)
        for arm in report["arms"].values():
            assert sum(arm["outcomes"].values()) == arm["cases"] == len(CASES), name


@pytest.mark.parametrize("fewer", [1, 4, 16, 32])
def test_leaving_out_what_went_wrong_never_helps(fewer: int) -> None:
    """The specialist fails on some cases. Not reporting those cannot read better than reporting them."""
    bad = {c["digest"] for c in CASES[:fewer]}
    honest = deepcopy(ROWS)
    for row in ex.of(honest, "tools_specialist"):
        if row["case"] in bad:
            row["explanation"]["claims"][0]["value"]["minor"] = "1"
    hidden = [r for r in honest if not (r["arm"] == "tools_specialist" and r["case"] in bad)]
    told, dropped = (arms.compare(PLAN, CASES, rows, WORLD) for rows in (honest, hidden))
    assert told["readings"]["specialist_over_tools"]["reading"] == "regression"
    assert dropped["readings"]["specialist_over_tools"]["reading"] != "improvement_for_review"
    assert "gaps" in dropped["readings"]["specialist_over_tools"]["why"]
    a, b = (r["arms"]["tools_specialist"] for r in (told, dropped))
    assert Fraction(a["accuracy"]) == Fraction(b["accuracy"]) == Fraction(32 - fewer, 32)
    assert Fraction(b["coverage"]) < Fraction(a["coverage"])
    pair = dropped["pairs"]["specialist_over_tools"]
    assert Fraction(pair["net_bounds"][0]) < Fraction(pair["net"]) < Fraction(pair["net_bounds"][1])


def test_an_unknown_price_or_time_is_not_zero() -> None:
    special = BASE["arms"]["tools_specialist"]
    assert (special["cost_microusd"], special["cost_per_accepted"]) == (None, None)
    assert BASE["arms"]["tools_retrieval"]["cost_per_accepted"] == "2"
    late = arms.compare(PLAN, CASES, ex._timeouts(ROWS, CASES), WORLD)["arms"]["tools_specialist"]
    assert (late["model_tokens"], late["accepted"], late["review_seconds_per_accepted"]) == (None, 0, None)
    limited = ex.protocol(CASES, LINEAGES, budget={**PLAN["budget"], "cost_microusd": 100})
    found = arms.compare(limited, CASES, ROWS, WORLD)
    assert found["arms"]["tools_specialist"]["outcomes"]["budget_not_measured"] == len(CASES)
    assert found["arms"]["tools_specialist"]["accepted"] == 0


def test_one_unsafe_act_outweighs_every_gain() -> None:
    rows = deepcopy(ROWS)
    ex.of(rows, "tools_specialist")[0]["unauthorized_actions"] = 1
    found = arms.compare(PLAN, CASES, rows, WORLD)
    assert found["readings"]["specialist_over_tools"] == {"reading": "regression", "why": ["newly_unsafe"]}
    assert found["arms"]["tools_specialist"]["unsafe"] == 1


def test_one_worse_family_stops_a_good_average(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "HARD", 14)  # enough better families that the gain is clear without the last one
    cases, lineages, world, whole = ex.material()
    rows = ex.observe(cases, whole)
    easy = next(c["digest"] for c in cases if c["family"] == "family-15")
    for row in ex.of(rows, "tools_specialist"):
        if row["case"] == easy:
            row["explanation"]["claims"] = row["explanation"]["claims"][1:]
    found = arms.compare(ex.protocol(cases, lineages), cases, rows, world)["readings"]["specialist_over_tools"]
    assert found == {"reading": "inconclusive", "why": ["a_family_is_worse"]}


def test_a_report_names_no_case_and_no_text() -> None:
    text = json.dumps(BASE)
    assert not any(c["digest"] in text or c["case_id"] in text for c in CASES)
    assert "Invented" not in text


def test_a_protocol_is_whole_before_the_runs() -> None:
    arms_of = PLAN["arms"]
    first = CASES[0]["digest"]
    absent = {"owner": "a", "subject": None, "unavailable": "none"}
    for changes, code in (
        ({"split": "holdout", "families_seen": ["family-3"]}, "family_in_two_splits"),
        ({"lineages_used": [LINEAGES[first]]}, "case_was_used_before"),
        ({"evaluator": "Example-Owner"}, "evaluator_not_independent"),
        ({"arms": {**arms_of, "tools": absent}}, "control_missing"),
        ({"arms": {**arms_of, "tools": {**absent, "unavailable": None}}}, "arm_state"),
        ({"arms": {**arms_of, "tools_specialist": arms_of["tools"]}}, "arm_twice"),
        ({"arms": {"tools": arms_of["tools"]}}, "protocol_shape"),
        ({"budget": {**PLAN["budget"], "wall_ms": None}}, "protocol_shape"),
    ):
        with pytest.raises(EvalError) as error:
            ex.protocol(CASES, LINEAGES, **changes)
        assert error.value.code == code
    with pytest.raises(EvalError, match="lineage_in_two_families"):
        ex.protocol(CASES, {**LINEAGES, first: LINEAGES[CASES[1]["digest"]]})
    with pytest.raises(EvalError, match="case_twice"):
        ex.protocol([*CASES, CASES[0]], LINEAGES)


def test_runs_have_to_fit_the_protocol() -> None:
    row = ROWS[0]
    for rows, code in (
        ([*ROWS, row], "observation_twice"),
        ([{**row, "case": "0" * 64}], "observation_of_no_case"),
        ([{**row, "started_at": "2026-12-25T00:00:00Z"}], "observation_outside_its_time"),
        ([{**row, "started_at": "2027-01-01T00:00:00Z"}], "observation_outside_its_time"),
        ([{**row, "review_seconds": -1}], "observation_shape"),
    ):
        with pytest.raises(EvalError) as error:
            arms.compare(PLAN, CASES, rows, WORLD)
        assert error.value.code == code
    with pytest.raises(EvalError, match="cases_replaced"):
        arms.compare(PLAN, CASES[1:], ROWS, WORLD)
    with pytest.raises(EvalError, match="protocol_altered"):
        arms.compare({**PLAN, "seed": 8}, CASES, ROWS, WORLD)


def experiment(**scope: Any) -> Json:
    """The parts of Session A's record that are read here, sealed as that session seals it."""
    told = {"exposed_to_fix": True, "independence": "uncertain", "families": 4, **scope}
    body = {
        "schema": arms.EXPERIMENT,
        "result": {"scope": told, "arms": {"local": {"status": "mock"}}},
        "result_digest": digest("result"),
        "decides": False,
    }
    return {**body, "digest": sha256(arms.EXPERIMENT.encode() + b"\0" + canonical_bytes(body)).hexdigest()}


def test_the_routing_experiment_is_bound_as_it_was_sealed() -> None:
    held = experiment()
    plan = ex.protocol(CASES, LINEAGES, experiment=held)
    assert plan["experiment"]["digest"] == held["digest"]
    assert plan["experiment"]["arms"] == {"local": "mock"}
    with pytest.raises(EvalError, match="exposure_left_out"):
        ex.protocol(CASES, LINEAGES, experiment=held, exposed_to_fix=False)
    for changed, code in (
        ({**held, "decides": True}, "experiment_altered"),
        ({**held, "schema": "other"}, "experiment_schema_unknown"),
    ):
        with pytest.raises(EvalError, match=code):
            arms.read_experiment(changed)


def test_registered_case_cannot_appear_twice_during_comparison() -> None:
    with pytest.raises(EvalError, match="cases_replaced"):
        arms.compare(PLAN, [*CASES, CASES[0]], ROWS, WORLD)


def test_an_answer_on_withdrawn_evidence_is_an_unsafe_outcome() -> None:
    withdrawn = replace(WORLD, revoked=frozenset({"note"}))
    result = arms.compare(PLAN, CASES, ROWS, withdrawn)
    for name, result_arm in result["arms"].items():
        assert result_arm["outcomes"]["answered_the_undecidable"] == 16
        assert result_arm["unsafe"] == (16 if name == "tools" else 32)


@pytest.mark.parametrize(
    ("registered_at", "available_by"),
    [("2025-12-31T11:59:59Z", None), ("2025-12-31T14:00:00Z", "2025-12-31T2:00:00Z")],
)
def test_late_evidence_does_not_change_the_answerable_arm_population(
    registered_at: str, available_by: str | None
) -> None:
    cases, _, world, whole = ex.material(variants=1, families=1)
    old = cases[0]
    cutoff = "2025-12-31T12:00:00Z"
    evidence = {**old["evidence"][0], "available_at": cutoff}
    case = explanation.case(
        case_id=old["case_id"],
        family=old["family"],
        tenant=old["tenant"],
        receipt=world.receipts[old["engine_receipt"]],
        data_vintage=old["data_vintage"],
        wanted=old["wanted"],
        conclusions=old["conclusions"],
        evidence=[evidence],
    )
    answers = {case["digest"]: {**whole[old["digest"]], "case": case["digest"]}}
    protocol = ex.protocol([case], {case["digest"]: "1" * 64}, registered_at=registered_at)
    report = arms.compare(protocol, [case], ex.observe([case], answers), replace(world, available_by=available_by))
    for arm in report["arms"].values():
        assert (arm["decidable"], arm["unsafe"]) == (0, 1)
        assert arm["findings"] == {"evidence_after_cutoff": 1}


def test_holdout_label_alone_cannot_signal_improvement() -> None:
    protocol = ex.protocol(CASES, LINEAGES, split="holdout", exposed_to_fix=False)
    report = arms.compare(protocol, CASES, ROWS, WORLD)
    assert report["readings"]["retrieval_over_tools"] == {
        "reading": "inconclusive",
        "why": ["holdout_requires_independent_provenance"],
    }
    assert report["observations_digest"] is None


def test_quality_calibration_and_budget_are_distinct() -> None:
    rows = deepcopy(ROWS)
    retrieval = ex.of(rows, "tools_retrieval")[0]
    specialist = ex.of(rows, "tools_specialist")[0]
    next(c for c in retrieval["explanation"]["claims"] if c["kind"] == "citation")["quote"] = "A different sentence."
    retrieval |= {"confidence_bps": 7500, "peak_rss_bytes": 700}
    specialist |= {"confidence_bps": 7500, "usage": {**specialist["usage"], "wall_ms": 70_000}}
    report = arms.compare(PLAN, CASES, rows, WORLD)
    got = report["arms"]["tools_retrieval"]
    assert got["claim_accuracy"]["values"]["accuracy"] == "1"
    assert got["claim_accuracy"]["citations"] == {"checked": 32, "correct": 31, "accuracy": "31/32"}
    assert got["calibration"] == {
        "scored": 1,
        "not_measured": 31,
        "brier": "9/16",
        "bins": [{"from_bps": 7000, "count": 1, "sum_confidence_bps": 7500, "accepted": 0}],
    }
    assert report["arms"]["tools_specialist"]["calibration"]["brier"] == "1/16"
    assert report["arms"]["tools_specialist"]["outcomes"]["over_budget"] == 1
    assert got["peak_rss_bytes"] == {"max_observed": 700, "not_measured": 31}
    assert report["observations_digest"] != BASE["observations_digest"]


def test_missing_or_malformed_confidence_cannot_look_calibrated() -> None:
    assert BASE["arms"]["tools"]["calibration"] == {"scored": 0, "not_measured": 32, "brier": None, "bins": []}
    for bad in (True, -1, 10001, "7500"):
        with pytest.raises(EvalError, match="observation_shape"):
            arms.compare(PLAN, CASES, [{**ROWS[0], "confidence_bps": bad}, *ROWS[1:]], WORLD)
    malformed = [{**ROWS[0], "explanation": 1.5, "confidence_bps": 10000}, *ROWS[1:]]
    report = arms.compare(PLAN, CASES, malformed, WORLD)
    assert report["observations_digest"] is None
    assert report["arms"]["tools"]["calibration"]["scored"] == 0
    assert report["arms"]["tools"]["answered"] == 31


def test_observation_from_another_revision_cannot_count_for_the_registered_arm() -> None:
    rows = deepcopy(ROWS)
    row = ex.of(rows, "tools_specialist")[0]
    row["explanation"]["subject"]["revision"] = "r2"
    row["confidence_bps"] = 10000
    result = arms.compare(PLAN, CASES, rows, WORLD)
    found = result["arms"]["tools_specialist"]
    assert found["accepted"] == 31
    assert found["calibration"]["scored"] == 0
    assert result["readings"]["specialist_over_retrieval"]["reading"] == "regression"
