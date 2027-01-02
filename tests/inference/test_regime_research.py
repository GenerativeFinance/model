"""Cross-market research stays disabled and keeps holdout and feature clocks separate."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from inference.regime_cases import transfer_fixture
from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.routing.regimes.candidates import Prediction, ScoredInput
from gefi_model.routing.regimes.experiment import Study, Tape, TransferPlan, dataset_identity, evaluate, history
from gefi_model.routing.regimes.features import FeatureRow, Regime
from gefi_model.routing.regimes.metrics import Case, metrics
from gefi_model.routing.regimes.research import fit_tree, price_candidates, price_row, shift_features


def _study(*, held_family: bool) -> tuple[Study, tuple[Tape, ...]]:
    base, tapes = transfer_fixture(360)
    wire = base.to_wire()
    wire["research"] = TransferPlan(
        embargo_slots=base.features.window,
        held_asset="equity" if held_family else None,
        stress_start=(base.folds[-1].test_start + base.folds[-1].test_stop) // 2,
    ).to_wire()
    return Study.model_validate_json(canonical_bytes(wire)), tapes


@pytest.fixture(scope="module")
def result() -> dict[str, Any]:
    study, tapes = _study(held_family=True)
    return evaluate(study, tapes)


def test_research_requires_complete_separation_of_trailing_inputs() -> None:
    plan, _ = _study(held_family=True)
    too_short = plan.to_wire()
    too_short["research"]["embargo_slots"] = plan.features.window - 1
    with pytest.raises(ValidationError, match="embargo"):
        Study.model_validate_json(canonical_bytes(too_short))
    overstated = plan.to_wire()
    overstated["research"]["stress_start"] = plan.folds[-1].test_start
    with pytest.raises(ValidationError, match="stress boundary"):
        Study.model_validate_json(canonical_bytes(overstated))


def test_family_labels_can_change_scores_but_never_predictions_or_trial_artifacts(result: dict[str, Any]) -> None:
    plan, tapes = _study(held_family=True)
    changed = tuple(
        replace(tape, labels=tuple(row.model_copy(update={"state": "range"}) for row in tape.labels))
        if plan.holds(tape.market)
        else tape
        for tape in tapes
    )
    changed_plan = plan.model_copy(update={"dataset_sha256": dataset_identity(changed)})
    revised = evaluate(changed_plan, changed)
    assert revised["predictions_sha256"] == result["predictions_sha256"]
    assert revised["groups"] != result["groups"]
    receipt = result["research_receipt"]
    assert not receipt["enabled"]
    assert receipt["registry_status"] == "unavailable"
    assert result["qualifies"] == "nothing"
    assert revised["research_receipt"]["trials"] == receipt["trials"]
    for fold, trial in zip(plan.folds, receipt["trials"], strict=True):
        assert trial["training_markets"] == ["bond", "oil"]
        assert trial["training_stop_exclusive"] <= fold.calibration_start - plan.features.window
        assert trial["validation_stop_exclusive"] <= fold.test_start - plan.features.window
        assert trial["artifact_sha256"] == digest({k: v for k, v in trial.items() if k != "artifact_sha256"})
        tree = trial["price_tree"]
        assert len(tree["trials"]) == 12
        assert tree["selected"]["validation_brier_ppm"] == min(v["validation_brier_ppm"] for v in tree["trials"])


def test_stress_decisions_keep_subgroup_evidence_and_disallow_promotion(result: dict[str, Any]) -> None:
    held = {row["value"]: row for row in result["groups"] if row["group"] == "stress"}
    assert held["sealed"]["pooled_distribution_shift"]["by_scope"]["auxiliary_only"] > 0
    assert "volatility_ppm" in held["sterling"]["pooled_distribution_shift"]["by_feature"]
    shifted = held["sterling"]["arms"]
    assert shifted["price_tree"]["covered"] < shifted["threshold"]["covered"]
    assert shifted["price_tree"]["paired_vs_pooled"]["paired"] == shifted["threshold"]["trusted_labels"]
    assert all(assessment["decision"] == "retain_control" for assessment in result["transfer_assessment"])
    for assessment in result["transfer_assessment"]:
        guarded = {(row["group"], row["value"]) for row in assessment["holdouts"]}
        assert {("market", "equity"), ("market", "sealed"), ("held_asset", "equity")} <= guarded


def test_embargo_and_delayed_labels_keep_perturbations_out_of_fit(result: dict[str, Any]) -> None:
    plan, tapes = _study(held_family=True)
    fold = plan.folds[0]
    gap = plan.features.window
    changed = []
    late_slot = fold.learn_start + gap + 1
    tape = next(t for t in tapes if t.market.id == "bond")
    for state in ("trend", "volatile"):
        labels = []
        for label in tape.labels:
            if label.slot == late_slot:
                label = label.model_copy(update={"state": state, "available_at": tape.market.close_at(fold.test_start)})
            if (
                fold.calibration_start - gap <= label.slot < fold.calibration_start
                or fold.test_start - gap <= label.slot < fold.test_start
            ):
                label = label.model_copy(update={"state": state})
            labels.append(label)
        trial_tapes = tuple(replace(t, labels=tuple(labels)) if t is tape else t for t in tapes)
        trial = evaluate(plan.model_copy(update={"dataset_sha256": dataset_identity(trial_tapes)}), trial_tapes)
        changed.append(trial["research_receipt"]["trials"][0])

    assert changed[0] == changed[1]
    # The explicitly delayed target is removed, demonstrating that the label cutoff was exercised.
    first = result["research_receipt"]["trials"][0]
    assert changed[0]["training_sha256"] != first["training_sha256"]
    assert changed[0]["validation_sha256"] == first["validation_sha256"]


def test_price_support_rejects_price_shock_without_using_proxy_curve_scale() -> None:
    plan, tapes = _study(held_family=False)
    tape = next(t for t in tapes if t.market.id == "bond")
    rows = history(tape, plan.features)
    learn, cal = (
        [
            ScoredInput(rows[label.slot], label.state)
            for label in tape.labels
            if begin <= label.slot < end and not label.weak
        ]
        for begin, end in [(10, 125), (145, 200)]
    )
    learner, _ = price_candidates(learn, cal, plan.settings)
    tree, _ = fit_tree(learn, cal, plan.settings)
    assert learner is not None
    assert tree is not None
    row = rows[18]
    auxiliary_shock = row.model_copy(update={"values": (*row.values[:7], 10**8, *row.values[8:])})
    price_shock = row.model_copy(update={"values": (10**8, *row.values[1:])})
    assert shift_features(price_row(auxiliary_shock), learner) == ()
    assert tree.push(auxiliary_shock) == tree.push(row)
    assert learner.push(price_row(auxiliary_shock)) == learner.push(price_row(row))
    assert tree.push(price_shock).reason == "distribution_shift"
    assert learner.push(price_row(price_shock)).reason == "distribution_shift"
    missing = FeatureRow.model_validate_json(rows[0].model_dump_json())
    assert tree.push(missing).reason == "warmup"
    assert learner.push(price_row(missing)).reason == "warmup"


def test_abstention_reduces_macro_f1_without_weak_label_false_positives() -> None:
    truths: tuple[Regime | None, ...] = ("trend", "range", "volatile", None)
    cases = [Case("holdout", "tape", "equity", "venue", i, label) for i, label in enumerate(truths)]
    guessed = [
        Prediction("trend", (700000, 150000, 150000)),
        Prediction("trend", (700000, 150000, 150000)),
        Prediction(None, None, "distribution_shift"),
        Prediction("trend", (700000, 150000, 150000)),
    ]
    scores = metrics(cases, guessed, research=True)
    assert scores["macro_f1_ppm"] == 222222
    assert scores["trusted_coverage_ppm"] == 666667
    assert scores["coverage_ppm"] == 750000
    assert metrics(cases[:2], guessed[:2], research=True)["macro_f1_ppm"] is None
