from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from gefi_model.evaluation import claims
from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.quant import checks, control, lineage, reference
from gefi_model.profiles import quant as profile

NOW = "2026-12-24T12:00:00Z"
TOLERANCE = digest(checks.tolerances())
STUDY = next(c["input"] for c in checks.cases() if c["case_id"].startswith("Q01"))


def test_control_passes_and_every_seeded_fault_is_seen_by_its_own_check() -> None:
    result = checks.kill_matrix(TOLERANCE)
    assert result["control_clean"] is True
    assert (result["mutants"], result["survivors"], result["not_seen_by_intended_check"]) == (31, [], [])


def test_tolerances_cannot_move_after_declaration() -> None:
    with pytest.raises(EvalError, match="tolerance_changed"):
        checks.evaluate(control.answer, tolerance_digest="0" * 64)


def test_undeclared_fields_must_match_exactly() -> None:
    policy = checks.tolerances()
    assert checks.differences({"new_field": "1"}, {"new_field": "1.0000000000000001"}, policy) == ["$.new_field"]
    assert checks.differences({"a": 1}, {}, policy) == ["$"]
    assert checks.differences({"a": 1}, {"a": 1, "b": 2}, policy) == ["$.b"]


def test_a_study_that_peeks_is_caught_without_knowing_the_answer() -> None:
    def peeking(operation: str, value: dict[str, Any]) -> dict[str, Any]:
        """Pretends that everything was published at the start."""
        early = deepcopy(value)
        for row in early["observations"]:
            row["available_at"] = row["published_at"] = "2025-01-01T00:00:00Z"
            row["period_end"] = min(row["period_end"], "2024-12-31")
        return control.answer(operation, early)

    assert checks.invariance(peeking, STUDY)["state"] != "invariant"
    assert checks.invariance(control.answer, STUDY)["state"] == "invariant"


def test_a_study_that_ignores_its_data_does_not_pass_as_invariant() -> None:
    fixed = control.answer("study", STUDY)
    assert checks.invariance(lambda _op, _value: fixed, STUDY)["state"] == "not_exercised"


def test_reference_shares_no_code_with_the_control() -> None:
    names = {n for n in vars(reference) if callable(getattr(reference, n))}
    shared = [n for n in names if vars(control).get(n) is vars(reference)[n] and n not in ("Any", "deepcopy")]
    owned = [n for n in shared if getattr(vars(reference)[n], "__module__", "").startswith("gefi_model")]
    assert owned == []


def experiment(**changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "schema": "gefi.model.quant-experiment.v1",
        "experiment_id": "demo-1",
        "model": {"id": "demo", "version": "1"},
        "code_digest": "1" * 64,
        "environment_digest": "2" * 64,
        "dataset": {
            "id": "synthetic",
            "digest": "3" * 64,
            "rights": {"licence": "synthetic", "permitted_uses": ["research"], "expires_at": None},
            "vintage_policy": "latest_published_and_available_at_cutoff",
            "as_of": NOW,
            "published_through": "2026-11-30T00:00:00Z",
            "available_through": "2026-12-01T00:00:00Z",
        },
        "method": "rank long/short",
        "seed": 7,
        "windows": {
            "train_start": "2020-01-01",
            "train_end": "2024-12-31",
            "test_start": "2025-03-01",
            "test_end": "2026-11-30",
            "label_horizon_days": 30,
            "embargo_days": 5,
        },
        "costs": {"convention": "one_way_traded_notional", "bps": 10},
        "units": {"currency": "USD", "returns": "simple_decimal", "annualisation": "none"},
        "limits": ["synthetic prices"],
        "tolerance_digest": TOLERANCE,
        "reference_version": reference.VERSION,
    }
    return {**values, **changes}


def bundle(item: dict[str, Any], **run_changes: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    run = {
        "schema": "gefi.model.quant-run.v1",
        "experiment_digest": digest(item),
        "model": item["model"],
        "output_digest": "4" * 64,
        "state": "passed",
        "evidence_class": "simulated_backtest",
        "finished_at": NOW,
        **run_changes,
    }
    report = {
        "schema": "gefi.model.quant-report.v1",
        "report_id": "report-1",
        "experiment_digest": digest(item),
        "model": item["model"],
        "run_digests": [digest(run)],
        "evidence_class": "simulated_backtest",
        "generated_at": NOW,
        "valid_until": "2027-01-24T12:00:00Z",
    }
    return report, [run]


def lineage_findings(
    item: dict[str, Any], report: dict[str, Any], runs: list[dict[str, Any]], **changes: Any
) -> list[str]:
    keys = {"now": NOW, "dataset_digest": "3" * 64, "tolerance_digest": TOLERANCE, **changes}
    result = lineage.check_report(report, item, runs, **keys)
    assert result["production_validation"] is False
    found: list[str] = result["findings"]
    assert result["conclusion"] == ("blocked" if found else "ready_for_human_review")
    return found


def test_complete_lineage_only_reaches_human_review() -> None:
    item = experiment()
    assert lineage_findings(item, *bundle(item)) == []


def test_each_broken_link_blocks_the_conclusion() -> None:
    item = experiment()
    report, runs = bundle(item)
    assert lineage_findings(item, report, runs, dataset_digest="9" * 64) == ["dataset_digest_mismatch"]
    assert lineage_findings(item, report, runs, tolerance_digest="9" * 64) == ["tolerance_changed"]
    assert lineage_findings(item, report, runs, use="training") == ["use_not_permitted"]
    assert lineage_findings(item, report, runs, now="2027-02-01T00:00:00Z") == ["report_expired"]
    assert "run_digest_mismatch" in lineage_findings(item, report, [{**runs[0], "output_digest": "5" * 64}])
    assert "no_run" in lineage_findings(item, report, [])
    mixed = {**report, "model": {"id": "demo", "version": "2"}}
    assert lineage_findings(item, mixed, runs) == ["mixed_model_versions"]
    assert lineage_findings(item, {**report, "evidence_class": "reproduced"}, runs) == ["evidence_overclaimed"]
    stale = {**report, "generated_at": "2026-12-24T11:00:00Z"}
    assert lineage_findings(item, stale, runs) == ["report_older_than_run"]
    assert lineage_findings(item, *bundle(item, state="inconclusive")) == ["run_inconclusive"]
    assert lineage_findings({**item, "seed": None}, report, runs)[0].startswith("schema:")


@pytest.mark.parametrize(
    ("section", "change", "code"),
    [
        ("dataset", {"rights": None}, "rights_missing"),
        ("dataset", {"available_through": "2026-12-25T00:00:00Z"}, "data_after_as_of"),
        ("dataset", {"published_through": "2026-12-02T00:00:00Z"}, "published_after_available"),
        ("windows", {"test_start": "2025-01-20"}, "train_test_overlap"),
        ("windows", {"test_end": "2025-01-20"}, "window_reversed"),
        ("costs", {"convention": "not_modelled"}, "costs_not_modelled"),
    ],
)
def test_experiment_rules(section: str, change: dict[str, Any], code: str) -> None:
    item = experiment()
    item[section] = {**item[section], **change}
    assert lineage.check_experiment(item, now=NOW) == [code]


def test_divergence_is_named_and_not_guessed() -> None:
    old = experiment()

    def state(new: dict[str, Any], output: str) -> tuple[str, bool]:
        out = lineage.explain(old, new, "a", output)
        return out["state"], out["human_method_review"]

    assert state(old, "a") == ("reproduced", False)
    assert state(old, "b") == ("unexplained_divergence", True)
    assert state(experiment(seed=8), "b") == ("divergence_with_one_change", False)
    assert state(experiment(seed=8), "a") == ("changed_without_effect", False)
    assert state(experiment(method="other"), "b") == ("divergence_with_one_change", True)
    assert state(experiment(method="other", seed=8), "b") == ("divergence_not_attributable", True)


def test_committed_profiles_say_that_a_person_decides() -> None:
    held = profile.profile()
    assert "financial" in str(held).casefold()


RECEIPT = claims.calculation_receipt(
    engine="control",
    version="1",
    source_digest="1" * 64,
    operation="tail",
    value={"losses": ["1"]},
    answer={"value": {"value_at_risk": "9"}},
    state="passed",
)


def review(**changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "schema": "gefi.model.engineering-review.v1",
        "subject": "tail-check",
        "assumptions": [{"text": "Losses are positive amounts.", "basis": "documented"}],
        "values": [
            {
                "label": "var",
                "value": "9",
                "unit": "USD",
                "receipt_digest": RECEIPT["digest"],
                "path": "value/value_at_risk",
            }
        ],
        "conclusions": [
            {"text": "Value at risk is 9 in this case.", "scope": "case", "status": "supported", "values": ["var"]}
        ],
        "proposed_tests": [],
    }
    return {**values, **changes}


def conclusion(**changes: Any) -> dict[str, Any]:
    return review(conclusions=[{**review()["conclusions"][0], **changes}])


def codes(item: dict[str, Any], receipts: list[dict[str, Any]] | None = None) -> set[str]:
    return {f.split(":")[0] for f in claims.check_review(item, [RECEIPT] if receipts is None else receipts)}


def test_every_reported_number_needs_a_receipt() -> None:
    assert codes(review()) == set()
    assert codes(conclusion(text="Value at risk is 9.5 in this case.")) == {"uncited_number"}
    assert codes(conclusion(text="This is approved.")) == {"claims_approval"}
    assert codes(conclusion(values=[])) >= {"supported_without_evidence"}
    assert codes(conclusion(scope="production")) == {"production_claim_from_benchmark"}
    assert codes(conclusion(status="unsupported")) == {"test_proposal_missing"}
    assert codes(review(), []) >= {"supported_by_unverified_receipt"}
    failed = claims.calculation_receipt(
        engine="control",
        version="1",
        source_digest="1" * 64,
        operation="tail",
        value={"losses": ["1"]},
        answer={"value": {"value_at_risk": "9"}},
        state="failed",
    )
    moved = review(values=[{**review()["values"][0], "receipt_digest": failed["digest"]}])
    assert codes(moved, [failed]) == {"supported_by_unverified_receipt"}


@pytest.mark.parametrize("text", ["$5M", "25bp", "1.5x", "USD5", "3e6", "7bn", "12%", "\u20ac4k"])
def test_an_amount_with_its_unit_written_on_is_still_an_amount(text: str) -> None:
    assert codes(conclusion(text=f"The loss is {text} here.")) == {"uncited_number"}


@pytest.mark.parametrize("text", ["GF-M38", "2026-12-24", "form 10-K", "v2 of it", "a 3D view", "0a1b2c3d"])
def test_names_are_not_amounts(text: str) -> None:
    assert codes(conclusion(text=f"See {text}, value 9.")) == set()


@pytest.mark.parametrize(
    ("path", "value"), [("value/none", "None"), ("value/empty", "None"), ("value/yes", "True"), ("value/all", "['9']")]
)
def test_only_a_value_that_is_there_can_be_cited(path: str, value: str) -> None:
    held = claims.calculation_receipt(
        engine="control",
        version="1",
        source_digest="1" * 64,
        operation="tail",
        value={"losses": ["9"]},
        answer={"value": {"empty": None, "yes": True, "all": ["9"]}},
        state="passed",
    )
    item = {**review()["values"][0], "receipt_digest": held["digest"], "path": path, "value": value}
    said = {**review()["conclusions"][0], "text": "It holds."}
    assert codes(review(values=[item], conclusions=[said]), [held]) == {"value_not_in_receipt"}


@pytest.mark.parametrize("bad", ["nan", "inf", "", "1/0", None, [], {}])
def test_an_unreadable_answer_is_a_finding_and_not_the_end(monkeypatch: pytest.MonkeyPatch, bad: Any) -> None:
    few = [c for c in checks.cases() if c["operation"] in ("black76", "tail")]
    monkeypatch.setattr(checks, "cases", lambda: few)

    def broken(operation: str, value: dict[str, Any]) -> dict[str, Any]:
        found = control.answer(operation, value)
        return {"value": dict.fromkeys(found["value"], bad)} if "value" in found else found

    result = checks.evaluate(broken, tolerance_digest=TOLERANCE)
    assert result["state"] == "failed"
    assert any(f.startswith("balance:unreadable") for row in result["rows"] for f in row["findings"])


@pytest.mark.parametrize("bad", ["inf", "1e30", "-1"])
def test_a_volatility_that_cannot_be_priced_does_not_stop_the_check(bad: str) -> None:
    case = next(c for c in checks.cases() if c["operation"] == "implied_volatility" and "error" not in c["expected"])
    found = checks.balances("implied_volatility", case["input"], {"volatility": bad}, checks.tolerances())
    assert found == ["volatility_outside_range"]


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"value": 1, "error": "X"},
        {"value": float("nan")},
        {"value": {"price": "1e400000000"}},
        {"value": {"price": ["1E-0400000000"]}},
        {"value": {"price": "9" * 1001}},
    ],
)
def test_an_answer_without_the_agreed_shape_is_a_finding(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    few = checks.cases()[:3]
    monkeypatch.setattr(checks, "cases", lambda: few)
    assert checks.evaluate(lambda *_: answer, tolerance_digest=TOLERANCE)["state"] == "failed"


def test_a_model_cannot_supply_an_expected_value() -> None:
    test = {"title": "x", "input": None, "expected_from": "reference"}
    assert codes(review(proposed_tests=[test])) == set()
    assert codes(review(proposed_tests=[{**test, "expected": "42"}])) != set()


def test_replay_detects_differences_in_a_reused_answer_buffer() -> None:
    buffer: dict[str, Any] = {}
    calls = 0

    def reuses_output(operation: str, config: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        buffer.clear()
        buffer.update(value={"amount": str(calls)})
        config.clear()
        return buffer

    candidate = checks.guarded(reuses_output)
    config = deepcopy(STUDY)
    first, second = candidate("study", config), candidate("study", config)
    assert (first, second) == ({"value": {"amount": "1"}}, {"value": {"amount": "2"}})
    assert config == STUDY
