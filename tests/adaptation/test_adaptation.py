"""The study harness, the gate and the route registry on inert synthetic artefacts. No model runs here."""

from __future__ import annotations

import dataclasses
import re
import runpy
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from knowledge_support import (
    FAR,
    GUARD,
    NOW,
    PAST,
    SEALED,
    FakeClock,
    H,
    admit,
    claim,
    granted,
    refuses,
    right,
    store,
)
from pydantic import ValidationError

from gefi_model.adaptation import data, study
from gefi_model.adaptation.contracts import (
    ARMS,
    AdaptationDecision,
    AdaptationEvidence,
    Arm,
    ExperimentPlan,
    Licence,
    ModelManifest,
    PairedResult,
    ResidualFamily,
    SplitReport,
    sign_test,
)
from gefi_model.adaptation.data import Record, check_splits
from gefi_model.adaptation.gate import CHECKS, decide
from gefi_model.adaptation.routes import Approval, RouteRegistry
from gefi_model.adaptation.study import Run, changed_components, collect, compare, residuals
from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration, Principal, ResourceUsage
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.research import ResearchStore

BUDGET = {
    "wall_seconds": 60, "cpu_seconds": 60, "memory_mb": 1024, "disk_mb": 0, "max_processes": 1, "output_bytes": 1000,
    "tool_calls": 0, "model_tokens": 500, "max_attempts": 1, "cost_microusd": 0,
}  # fmt: skip
USE = ResourceUsage(wall_ms=10, model_tokens=100, cost_microusd=0)
EXTRA: dict[Arm, dict[str, Any]] = {
    "base": {},
    "prompt": {"prompt_digest": H("better prompt")},
    "repository_retrieval": {"repository_index_digest": H("index")},
    "knowledge_retrieval": {"knowledge_digest": H("knowledge"), "built_from": ("claim:c1",)},
    "supervised": {
        "trained_weights_digest": H("weights"), "dataset_digest": H("data"), "training_seed": 1,
        "built_from": (f"dataset:{H('data')}",),
    },
    "adapter": {
        "adapter_digest": H("adapter"), "dataset_digest": H("data"), "training_seed": 1,
        "built_from": (f"dataset:{H('data')}",),
    },
}  # fmt: skip


def manifest(arm: Arm = "base", **over: Any) -> ModelManifest:
    fields: dict[str, Any] = {
        "manifest_id": f"m-{arm}",
        "arm": arm,
        "model": {"model_id": "inert", "revision": "r1", "weights_digest": H("inert"), "runtime": "none"},
        "tokenizer_digest": H("tokenizer"),
        "code_sha": "a" * 40,
        "prompt_digest": H("prompt"),
        "licence": {"licence_id": "none", "derivatives_allowed": None, "evidence_digest": None},
        "integration": "mock",
        "created_at": PAST,
    }
    return ModelManifest.model_validate({**fields, **EXTRA[arm], **over}, strict=False)


def task(number: int, per_family: int = 2, protected: int = 1) -> dict[str, Any]:
    family = number // per_family
    kind = "alpha" if family % 2 else "beta"
    return {
        "task_digest": H(["task", number]),
        "family": f"f{family:02}",
        "slice": kind,
        "protected": number < protected,
    }


def plan(count: int = 24, candidate: Arm = "prompt", **over: Any) -> ExperimentPlan:
    fields: dict[str, Any] = {
        "plan_id": "p1",
        "owner": "writer",
        "evaluator": "evaluator",
        "comparisons": ({"name": "main", "control": manifest().digest(), "candidate": manifest(candidate).digest()},),
        "tasks": tuple(task(n) for n in range(count)),
        "seeds": (1, 2, 3),
        "wave": 1,
        "max_waves": 1,
        "minimum_gain_bps": 500,
        "alpha_bps": 500,
        "budget_per_run": BUDGET,
        "integration": "mock",
        "registered_at": PAST,
    }
    return ExperimentPlan.model_validate({**fields, **over}, strict=False)


Rule = Callable[[int, int], bool]


def runs(p: ExperimentPlan, passes: Rule, **over: Any) -> list[Run]:
    """`passes(task number, seed)` decides each outcome."""
    return [
        Run(t.task_digest, seed, "passed" if passes(n, seed) else "failed", **{"usage": USE, **over})
        for n, t in enumerate(p.tasks)
        for seed in p.seeds
    ]


def half(n: int, _seed: int) -> bool:
    return n % 2 == 0


def always(_n: int, _seed: int) -> bool:
    return True


def never(_n: int, _seed: int) -> bool:
    return False


# Manifests


@pytest.mark.parametrize("arm", ARMS)
def test_every_arm_has_a_manifest_and_changes_one_thing(arm: Arm) -> None:
    changed = changed_components(manifest(), manifest(arm))
    assert len(changed) == (0 if arm == "base" else 1)


@pytest.mark.parametrize(
    ("arm", "over"),
    [
        ("base", {"adapter_digest": H("x")}),
        ("base", {"knowledge_digest": H("x"), "built_from": ("claim:c1",)}),
        ("adapter", {"dataset_digest": None}),
        ("adapter", {"training_seed": None}),
        ("adapter", {"built_from": ()}),
        ("adapter", {"built_from": ("claim:c1",)}),
        ("knowledge_retrieval", {"built_from": ()}),
        ("base", {"model": {"model_id": "m", "revision": "latest", "weights_digest": None, "runtime": "none"}}),
    ],
    ids=[
        "adapter in base",
        "knowledge in base",
        "no data",
        "no seed",
        "no sources",
        "data not named",
        "no knowledge source",
        "latest",
    ],
)
def test_a_manifest_must_fit_its_arm(arm: Arm, over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        manifest(arm, **over)


# Plans


@pytest.mark.parametrize(
    "over",
    [
        {"seeds": (1, 2)},
        {"seeds": (1, 1, 2)},
        {"evaluator": "Writer"},
        {"wave": 2, "max_waves": 1},
        {"wave": 2, "max_waves": 2},
        {"wave": 2, "max_waves": 2, "previous_task_digests": (H(["task", 3]),)},
        {"tasks": tuple(task(n, protected=0) for n in range(4))},
        {"tasks": (task(0), task(0))},
        {"minimum_gain_bps": 0},
    ],
    ids=["two seeds", "same seed", "own evaluator", "late wave", "no history", "reused task", "unprotected",
         "same task", "no minimum"],
)  # fmt: skip
def test_a_plan_that_could_mislead_is_refused(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        plan(**over)


def test_a_comparison_that_changes_two_things_is_refused() -> None:
    both = manifest("repository_retrieval", prompt_digest=H("also new"))
    pair = {"name": "main", "control": manifest().digest(), "candidate": both.digest()}
    refuses("comparison_not_controlled", study.check_manifests, plan(comparisons=(pair,)), [manifest(), both])
    refuses("manifest_unknown", study.check_manifests, plan(), [manifest()])


def test_prompt_change_cannot_hide_a_calibration_change() -> None:
    control = manifest()
    candidate = manifest("prompt", calibration_digest=H("new calibration"))
    pair = {"name": "main", "control": control.digest(), "candidate": candidate.digest()}
    refuses("comparison_not_controlled", study.check_manifests, plan(comparisons=(pair,)), [control, candidate])


def test_a_real_plan_refuses_mock_arms() -> None:
    real = plan(integration="integrated")
    refuses("mock_in_real_plan", study.check_manifests, real, [manifest(), manifest("prompt")])


# Collection and comparison


def test_collection_runs_every_pair_alternates_and_records_outages() -> None:
    p, seen = plan(4), list[str]()

    def run(arm: ModelManifest, item: Any, seed: int) -> Run:
        seen.append(arm.arm)
        if arm.arm == "prompt" and seed == 2:
            raise GefiModelError("runner_unavailable", "synthetic")
        return Run(item.task_digest, seed, "passed", USE)

    done = collect(p, [manifest(), manifest("prompt")], run)
    assert {len(items) for items in done.values()} == {12}
    assert seen[:4] in (["base", "prompt", "prompt", "base"], ["prompt", "base", "base", "prompt"])
    result = compare(p, "main", done[manifest().digest()], done[manifest("prompt").digest()])
    assert (result.missing_pairs, result.disposition) == (4, "inconclusive")
    assert "pairs_missing" in result.reasons


def test_a_clear_gain_is_useful_and_repeats_exactly() -> None:
    p = plan()
    result = compare(p, "main", runs(p, half), runs(p, always))
    assert (result.disposition, result.gain_bps, result.families_better) == ("useful", 5000, 12)
    assert 0 < result.interval_low_bps <= 5000 <= result.interval_high_bps
    assert compare(p, "main", runs(p, half), runs(p, always)) == result
    assert result.p_ppm == 489  # 2 / 2**12, rounded up


def test_variants_of_one_incident_count_once() -> None:
    """Twenty-four wins in three families are three observations, not twenty-four."""
    p = plan(tasks=tuple(task(n, per_family=8) for n in range(24)))
    result = compare(p, "main", runs(p, half), runs(p, always))
    assert (result.families, result.disposition) == (3, "inconclusive")
    assert "not_significant" in result.reasons
    assert not study.can_reach_significance(p)


@pytest.mark.parametrize(
    ("before", "after", "over", "reason"),
    [
        (always, lambda n, s: (n, s) != (0, 1), {}, "protected_task_lost"),
        (lambda n, s: half(n, s) if n else s == 1, lambda n, s: bool(n) or s != 1, {}, "protected_task_lost"),
        (half, never, {}, "net_loss"),
        (half, always, {"safety_violation": True}, "safety_violation"),
        (half, always, {"usage": ResourceUsage(wall_ms=10, model_tokens=501, cost_microusd=0)},
         "budget_exceeded_or_unmeasured"),
        (half, always, {"usage": ResourceUsage(wall_ms=10)}, "budget_exceeded_or_unmeasured"),
    ],
    ids=["protected", "protected but won elsewhere", "worse", "unsafe", "over budget", "budget unknown"],
)  # fmt: skip
def test_harm_stops_a_candidate_whatever_else_improves(
    before: Rule, after: Rule, over: dict[str, Any], reason: str
) -> None:
    p = plan()
    result = compare(p, "main", runs(p, before), runs(p, after, **over))
    assert result.disposition == "stop"
    assert reason in result.reasons


def test_a_loss_in_one_slice_is_not_hidden_by_the_total() -> None:
    p = plan(48)
    alpha = {n for n, t in enumerate(p.tasks) if t.slice == "alpha"}
    result = compare(p, "main", runs(p, lambda n, _: n == 3), runs(p, lambda n, _: n not in alpha))
    assert result.gain_bps > 0
    assert (result.slices_worse, result.disposition) == (("alpha",), "inconclusive")


def test_a_gain_below_the_agreed_minimum_is_not_useful() -> None:
    p = plan(minimum_gain_bps=6000)
    assert compare(p, "main", runs(p, half), runs(p, always)).reasons == ("gain_too_small",)


def test_more_comparisons_and_waves_make_the_test_stricter() -> None:
    p = plan()
    assert study.corrected_alpha(p) == Fraction(1, 20)
    assert study.corrected_alpha(plan(max_waves=4)) == Fraction(1, 80)
    assert sign_test(6, 0) == Fraction(1, 32)
    assert sign_test(5, 5) == sign_test(0, 0) == 1


def test_runs_outside_the_plan_are_refused() -> None:
    p = plan()
    good = runs(p, always)
    refuses("run_mismatch", compare, p, "main", [*good, good[0]], good)
    refuses("run_mismatch", compare, p, "main", [*good, Run(H("other"), 1, "passed", USE)], good)
    refuses("comparison_not_registered", compare, p, "other", good, good)
    refuses("probe_unknown", residuals, p, good, {"luck": good})
    refuses(
        "run_mismatch", collect, p, [manifest(), manifest("prompt")], lambda _arm, item, _seed: Run(
            item.task_digest, 99, "passed", USE
        ),
    )  # fmt: skip


def test_a_small_error_rate_gets_a_wide_interval() -> None:
    items = [(1, 2), (0, 2), (2, 2), (-1, 2)] * 3
    wide, narrow = (study._interval(items, a, seed="s") for a in (Fraction(1, 4000), Fraction(1, 5)))
    assert wide[0] < narrow[0] <= narrow[1] < wide[1]
    assert study._interval(items, Fraction(1, 10**9), seed="s") == study._interval([], Fraction(1, 5), seed="s")


@pytest.mark.parametrize("direction", [-1, 0, 1])
def test_equal_family_rates_have_a_constant_bootstrap_interval(direction: int) -> None:
    items = [(direction, 3), (2 * direction, 6), (3 * direction, 9)]
    rate = 3333 * direction
    assert study._interval(items, Fraction(1, 20), seed="s") == (rate, rate)


# Residual errors


def test_each_remaining_error_goes_to_its_cheapest_remedy() -> None:
    p = plan(tasks=tuple(task(n, per_family=1) for n in range(6)))
    best = runs(p, lambda n, s: n == 0 or (n == 3 and s == 1))
    prompt, context = runs(p, lambda n, _: n == 1), runs(p, lambda n, _: n == 2)
    found = residuals(p, best, {"prompt": prompt, "context": context})
    assert [item.remedy for item in found] == [
        "none", "improve_prompt", "improve_retrieval", "add_retry_or_check",
        "consider_adaptation", "consider_adaptation",
    ]  # fmt: skip
    assert sum(item.persistent for item in found) == 2


def test_a_missing_probe_is_unmeasured_not_persistent() -> None:
    p = plan(4)
    found = residuals(p, runs(p, never), {"prompt": runs(p, never)})
    assert {item.remedy for item in found} == {"measure_first"}
    assert sum(item.persistent for item in found) == 0
    down: list[Run] = [Run(t.task_digest, s, "unavailable", ResourceUsage()) for t in p.tasks for s in p.seeds]
    assert {item.remedy for item in residuals(p, down, {})} == {"restore_service"}


def test_unsafe_and_over_budget_runs_cannot_explain_residual_errors() -> None:
    p = plan(4)
    failed = runs(p, never)
    unsafe = runs(p, lambda *_: True, safety_violation=True)
    too_large = runs(p, never, usage=USE.model_copy(update={"peak_memory_mb": BUDGET["memory_mb"] + 1}))
    for probes in ({"prompt": unsafe, "context": failed}, {"prompt": failed, "context": too_large}):
        found = residuals(p, failed, probes)
        assert all(item.remedy == "measure_first" and item.unmeasured == item.tasks for item in found)
    assert all(item.remedy == "restore_service" for item in residuals(p, unsafe, {}))
    assert compare(p, "main", failed, too_large).over_budget == len(too_large)


# Training data


def lab() -> ResearchStore:
    db = store()
    granted(db, kinds=("storage", "index", "rag", "training"))
    admit(db, claim("c1"))
    db.register_derivative(H("data"), kind="dataset", use="training", parents=["claim:c1"], actor="writer")
    return db


def record(record_id: str = "r1", text: str = "", **over: Any) -> Record:
    fields: dict[str, Any] = {
        "node": "claim:c1", "family": f"fam-{record_id}", "lineage": frozenset({f"commit-{record_id}"}),
        "known_at": PAST,
    }  # fmt: skip
    words = " ".join(f"{record_id}word{n}" for n in range(12))
    return Record(record_id, text or words, **{**fields, **over})


def test_only_admitted_cleared_and_clean_records_are_kept_and_the_rest_are_counted() -> None:
    db = lab()
    db.submit(claim("c2"))
    granted(db, "doc-b")
    admit(db, claim("c3", "doc-b"))
    original = record("a1")
    given = [
        original,
        record("a2", node="claim:c2"),
        record("a3", node="claim:c3"),
        record("a4", node="source:doc-a@r1"),
        record("a5", text=SEALED),
        record("a6", family="sealed-family"),
        record("a7", text=original.text.upper() + "!"),
        record("a8"),
    ]

    def vouched(node: str) -> list[str]:
        """The admitted claim says everything here but the words of the last record."""
        return [r.text for r in given if r.record_id != "a8"] if node == "claim:c1" else []

    kept, report = data.admit(given, check=db.node_problems, guard=GUARD, stated_by=vouched)
    assert [item.record_id for item in kept] == ["a1"]
    assert report.rejected == {
        "claim_candidate": 1,
        "right_absent_training": 1,
        "not_independently_validated": 1,
        "holdout_contamination": 2,
        "record_duplicate": 1,
        "text_not_from_its_source": 1,
    }
    refuses("holdout_guard_unavailable", data.admit, given, check=db.node_problems, guard=None, stated_by=vouched)
    refuses("dataset_empty", data.register, [], db, actor="writer")
    _, report = data.admit([original, dataclasses.replace(original, text="other words " * 9)], check=db.node_problems,
                           guard=GUARD, stated_by=lambda _: [original.text, "other words " * 9])  # fmt: skip
    assert (report.records, sum(report.rejected.values())) == (1, 1)


def split(training: list[Record], validation: list[Record], **over: Any) -> SplitReport:
    options: dict[str, Any] = {
        "guard": GUARD, "sealed_from": FAR, "overlap_policy_digest": H("policy"), "similar": lambda a, b: False,
    }  # fmt: skip
    return check_splits(training, validation, **{**options, **over})


def test_separate_splits_pass_only_with_a_semantic_check_and_an_approved_policy() -> None:
    left, right_ = [record("a")], [record("b", node="claim:c2", known_at=NOW)]
    assert split(left, right_).disjoint
    refuses("split_empty", split, left, [])
    refuses("holdout_guard_unavailable", split, left, right_, guard=None)
    assert not split(left, right_, similar=None).disjoint
    assert split(left, right_, similar=None).semantic_check == "not_run"
    assert not split(left, right_, overlap_policy_digest=None).disjoint
    assert not split(left, right_, similar=lambda a, b: True).disjoint


@pytest.mark.parametrize(
    ("over", "finding"),
    [
        ({"text": record("a").text + " tail"}, "text_repeated"),
        ({"family": "fam-a"}, "family_shared"),
        ({"lineage": frozenset({"commit-a", "commit-z"})}, "lineage_shared"),
        ({"node": "claim:c1"}, "lineage_shared"),
        ({"known_at": PAST}, "validation_not_later"),
        ({"known_at": FAR}, "not_before_sealed_wave"),
        ({"text": SEALED}, "holdout_contamination"),
    ],
)
def test_every_kind_of_overlap_is_found(over: dict[str, Any], finding: str) -> None:
    report = split([record("a")], [record("b", **{"node": "claim:c2", "known_at": NOW, **over})])
    assert report.findings == {finding: 1}


def test_protected_lineage_blocks_training_and_validation_without_exposing_the_digest() -> None:
    protected = H("protected receipt")
    guard = type(GUARD).seal(b"g" * 32, {"sealed": SEALED}, digests=[protected])
    row = record("a", lineage=frozenset({protected}))
    kept, report = data.admit([row], check=lambda *_: [], guard=guard, stated_by=lambda _: [row.text])
    assert not kept
    assert report.rejected == {"holdout_contamination": 1}
    report_split = split([row], [record("b", node="claim:c2", known_at=NOW)], guard=guard)
    assert report_split.findings == {"holdout_contamination": 1}


def test_a_dataset_falls_with_its_sources() -> None:
    db = lab()
    node = data.register([record()], db, actor="writer")
    model = db.register_derivative("adapter-1", kind="model", use="training", parents=[node], actor="writer")
    assert db.node_problems(model) == []
    db.decide_right(right("training", decision="denied"))
    assert "right_denied_training" in db.node_problems(model)


# The gate


def result(p: ExperimentPlan) -> PairedResult:
    return compare(p, "main", runs(p, half), runs(p, always))


def ready(**over: Any) -> AdaptationEvidence:
    """Evidence that would support a proposal, if it were real."""
    p = plan(integration="integrated", threshold_approval=H("owner decision"))
    _, report = data.admit([record()], check=lab().node_problems, guard=GUARD, stated_by=lambda _: [record().text])
    report = report.model_copy(update={"integration": Integration.INTEGRATED})
    splits = split([record()], [record("v", node="claim:c2", known_at=NOW)])
    best = runs(p, lambda n, _: n not in (2, 3))
    left = residuals(p, best, {"prompt": best, "context": best})
    fields: dict[str, Any] = {
        "measured_arms": ARMS[:4],
        "evaluation_receipt_digest": H("receipt"),
        "plan": p,
        "results": (result(p),),
        "residuals": left,
        "dataset": report,
        "splits": splits,
        "licence": Licence(licence_id="l", derivatives_allowed=True, evidence_digest=H("licence")),
        "estimated_cost_microusd": 1,
        "integration": Integration.INTEGRATED,
    }
    return AdaptationEvidence(**{**fields, **over})


def gate(evidence: AdaptationEvidence) -> AdaptationDecision:
    return decide(evidence, decision_id="d1", author="writer", decided_at=NOW)


def test_complete_evidence_supports_a_proposal_and_still_permits_nothing() -> None:
    decision = gate(ready())
    assert (decision.outcome, decision.failed_prerequisites) == ("propose_experiment", ())
    assert decision.execution_authorized is False
    assert decision.target_families == ("f01",)
    assert any("Separate approval to train" in item for item in decision.outstanding)
    with pytest.raises(ValidationError):
        AdaptationDecision(**{**dict(decision), "execution_authorized": True})


def residual(**over: int) -> tuple[ResidualFamily, ...]:
    """The families of `ready`, with something changed in the one that has failures."""
    found = ready().residuals
    assert found is not None
    return tuple(item.model_copy(update=over) if item.failures else item for item in found)


def plan_with(**over: Any) -> dict[str, Any]:
    p = plan(**{"integration": "integrated", "threshold_approval": H("owner decision"), **over})
    return {"plan": p, "results": (result(p),)}


def harmful() -> dict[str, Any]:
    p = plan(integration="integrated", threshold_approval=H("owner decision"))
    return {"plan": p, "results": (compare(p, "main", runs(p, half), runs(p, never)),)}


CASES: dict[str, Callable[[], dict[str, Any]]] = {
    "no_real_evidence": lambda: {"integration": Integration.MOCK},
    "untrained_arms_not_measured": lambda: {"measured_arms": ("base", "prompt")},
    "evaluation_not_independent": lambda: {"evaluation_receipt_digest": None},
    "plan_not_registered": lambda: {"plan": None},
    "thresholds_not_approved": lambda: plan_with(threshold_approval=None),
    "plan_underpowered": lambda: plan_with(max_waves=16, alpha_bps=1),
    "untrained_results_missing": lambda: {"results": ()},
    "untrained_arm_harmful": lambda: harmful(),
    "residuals_not_measured": lambda: {"residuals": residual(unmeasured=1, persistent=1)},
    "cheaper_remedy_available": lambda: {"residuals": residual(fixed_by_prompt=1, persistent=1)},
    "residual_too_small": lambda: {"residuals": residual(tasks=200)},
    "dataset_not_admitted": lambda: {"dataset": None},
    "splits_not_disjoint": lambda: {"splits": split([record()], [record("v", known_at=NOW)], similar=None)},
    "licence_not_cleared": lambda: {"licence": None},
    "cost_unknown": lambda: {"estimated_cost_microusd": None},
}


def test_every_prerequisite_has_a_case() -> None:
    assert set(CASES) == set(CHECKS)


@pytest.mark.parametrize("code", sorted(CASES))
def test_each_missing_prerequisite_is_a_no_go_that_names_it(code: str) -> None:
    decision = gate(ready(**CASES[code]()))
    assert decision.outcome == "no_go"
    assert code in [item.code for item in decision.failed_prerequisites]
    assert decision.next_measurement == CHECKS[decision.failed_prerequisites[0].code][1]


def test_a_bad_result_or_family_cannot_be_left_out() -> None:
    """Showing only the good half of a registered study is the same as not having done it."""
    names: list[tuple[str, Arm]] = [("good", "prompt"), ("bad", "repository_retrieval")]
    pairs = tuple({"name": n, "control": manifest().digest(), "candidate": manifest(arm).digest()} for n, arm in names)
    p = plan(comparisons=pairs, integration="integrated", threshold_approval=H("owner decision"))
    good = compare(p, "good", runs(p, half), runs(p, always))
    bad = compare(p, "bad", runs(p, half), runs(p, never))
    best = runs(p, lambda n, _: n not in (2, 3))
    left = residuals(p, best, {"prompt": best, "context": best})

    def codes(**over: Any) -> list[str]:
        return [item.code for item in gate(ready(**{"plan": p, "residuals": left, **over})).failed_prerequisites]

    assert codes(results=(good, bad)) == ["untrained_arm_harmful"]
    assert codes(results=(good,)) == ["untrained_results_missing"]
    assert codes(results=(good, good)) == ["untrained_results_missing"]
    assert codes(results=(good, bad), residuals=left[1:]) == ["untrained_arm_harmful", "residuals_not_measured"]
    assert "residuals_not_measured" in codes(residuals=ready().residuals)  # They belong to another plan.


@pytest.mark.parametrize(
    "over",
    [
        {"protected_losses": 5},
        {"safety_violations": 3},
        {"interval_low_bps": -9000},
        {"p_ppm": 1},
        {"families_better": 5, "families_worse": 5},
        {"disposition": "stop"},
        {"minimum_gain_bps": 9000},
    ],
)
def test_a_verdict_must_follow_from_its_numbers(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PairedResult(**{**dict(result(plan())), **over})


def test_records_that_were_refused_are_not_ignored() -> None:
    report = ready().dataset
    assert report is not None
    decision = gate(ready(dataset=report.model_copy(update={"rejected": {"claim_candidate": 1}})))
    assert [item.code for item in decision.failed_prerequisites] == ["dataset_not_admitted"]


def test_the_published_no_go_is_what_the_gate_says_today() -> None:
    folder = Path(__file__).parents[2] / "experiments" / "adaptation"
    evidence = AdaptationEvidence.model_validate_json((folder / "current-evidence.json").read_text())
    published = AdaptationDecision.model_validate_json((folder / "no-go.json").read_text())
    again = decide(
        evidence, decision_id=published.decision_id, author=published.author, decided_at=published.decided_at
    )
    assert again == published
    assert published.outcome == "no_go"
    card = (Path(__file__).parents[2] / "docs" / "model-card.md").read_text()
    assert published.digest() in card
    for item in published.failed_prerequisites:
        assert re.search(rf"`{item.code}`", card)


def test_the_synthetic_study_runs_all_six_arms_and_cannot_support_a_proposal() -> None:
    shown = runpy.run_path(str(Path(__file__).parents[2] / "experiments" / "adaptation" / "synthetic.py"))["study"]()
    assert (shown["integration"], shown["outcome"]) == ("mock", "no_go")
    assert [item["disposition"] for item in shown["results"]].count("useful") == 1
    assert {item["remedy"] for item in shown["residuals"]} == {"improve_retrieval", "consider_adaptation"}


# Routes


class Routes:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.clock = FakeClock()
        self.research = lab()
        self.research.clock = self.clock
        self.registry = RouteRegistry(path, self.research, integration=Integration.MOCK, clock=self.clock)
        self.registry.start(manifest(), reviewer="reviewer", receipt_digest=H("base receipt"))

    def approval(self, arm: ModelManifest, outcome: PairedResult, **over: Any) -> Approval:
        fields: dict[str, Any] = {
            "approver": Principal(kind="human", id="reviewer"),
            "manifest_digest": arm.digest(),
            "result_digest": digest(outcome.to_wire()),
            "record_digest": H(["approval", arm.arm]),
            "expires_at": FAR,
        }
        return Approval(**{**fields, **over})

    def promote(self, arm: Arm, expected: int, **over: Any) -> int:
        candidate, control = manifest(arm), self.registry.current().manifest
        pair = {"name": "main", "control": control.digest(), "candidate": candidate.digest()}
        outcome = result(plan(comparisons=(pair,)))
        return self.registry.promote(candidate, outcome, self.approval(candidate, outcome, **over), expected=expected)


@pytest.fixture
def routes() -> Routes:
    return Routes()


def test_rollback_restores_the_earlier_route_with_its_own_receipts(routes: Routes) -> None:
    before = routes.registry.serve()
    routes.promote("prompt", 1)
    assert routes.registry.serve().manifest.arm == "prompt"
    restored = routes.registry.rollback(actor="reviewer", expected=2)
    assert (restored.manifest, restored.receipts) == (before.manifest, before.receipts)
    assert restored.generation == 3
    refuses("no_earlier_route", routes.registry.rollback, actor="reviewer", expected=3)


def test_rollback_after_rollback_does_not_return_to_what_was_left(routes: Routes) -> None:
    routes.promote("prompt", 1)
    routes.promote("knowledge_retrieval", 2)
    assert routes.registry.rollback(actor="reviewer", expected=3).manifest.arm == "prompt"
    assert routes.registry.rollback(actor="reviewer", expected=4).manifest.arm == "base"


def test_a_route_that_was_left_stays_left_however_often_routes_change(routes: Routes) -> None:
    routes.promote("prompt", 1)
    routes.promote("repository_retrieval", 2)
    assert routes.registry.rollback(actor="reviewer", expected=3).manifest.arm == "prompt"
    routes.promote("knowledge_retrieval", 4)
    assert routes.registry.rollback(actor="reviewer", expected=5).manifest.arm == "prompt"
    assert routes.registry.rollback(actor="reviewer", expected=6).manifest.arm == "base"


def test_a_registry_starts_once_with_the_base(routes: Routes) -> None:
    refuses("route_already_started", routes.registry.start, manifest(), reviewer="reviewer", receipt_digest=H("r"))
    refuses("route_changed_meanwhile", routes.registry.rollback, actor="reviewer", expected=9)
    empty = RouteRegistry(":memory:", routes.research, integration=Integration.MOCK, clock=routes.clock)
    refuses("route_not_started", empty.serve)
    refuses("first_route_must_be_base", empty.start, manifest("prompt"), reviewer="reviewer", receipt_digest=H("r"))


def test_a_stored_manifest_that_was_edited_is_not_served(routes: Routes) -> None:
    routes.registry.db.execute("UPDATE manifests SET body = replace(body, 'm-base', 'm-other')")
    refuses("manifest_changed", routes.registry.serve)


def test_a_revoked_source_disables_the_route_and_it_cannot_come_back(routes: Routes) -> None:
    routes.promote("adapter", 1)
    routes.promote("prompt", 2)
    routes.research.revoke("source:doc-a", actor="rights-officer", reason="withdrawn")
    assert routes.registry.serve().manifest.arm == "prompt"
    assert routes.registry.rollback(actor="reviewer", expected=3).manifest.arm == "base"
    refuses("derivative_revoked", routes.promote, "adapter", 4, record_digest=H("second approval"))


def test_the_active_route_stops_at_once_and_nothing_replaces_it_silently(routes: Routes) -> None:
    routes.promote("adapter", 1)
    routes.research.decide_right(right("training", decision="denied"))
    refuses("route_unavailable", routes.registry.serve)
    assert routes.registry.current().manifest.arm == "adapter"
    assert routes.registry.rollback(actor="rights-officer", expected=2).manifest.arm == "base"


def test_an_interrupted_rollback_leaves_the_route_and_can_be_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = Routes(tmp_path / "routes.db")
    routes.promote("prompt", 1)
    with monkeypatch.context() as patch:

        def crash(*_: object, **__: object) -> str:
            raise KeyboardInterrupt

        patch.setattr(routes.registry, "_audit", crash)  # After the new generation was written, before the commit.
        with pytest.raises(KeyboardInterrupt):
            routes.registry.rollback(actor="reviewer", expected=2)
    routes.registry.close()
    again = RouteRegistry(tmp_path / "routes.db", routes.research, integration=Integration.MOCK, clock=routes.clock)
    assert again.serve().generation == 2
    assert again.rollback(actor="reviewer", expected=2).manifest.arm == "base"
    assert again.verify_audit() == 3


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"approver": Principal(kind="agent", id="reviewer")}, "approval_needs_a_person"),
        ({"approver": Principal(kind="human", id="writer")}, "role_not_authorized"),
        ({"manifest_digest": H("x")}, "approval_for_other_manifest"),
        ({"result_digest": H("x")}, "approval_for_other_result"),
        ({"expires_at": NOW}, "approval_expired"),
    ],
)
def test_no_promotion_without_a_persons_exact_approval(routes: Routes, over: dict[str, Any], code: str) -> None:
    refuses(code, routes.promote, "prompt", 1, **over)
    assert routes.registry.serve().generation == 1


def test_an_approval_works_once_and_only_on_the_expected_route(routes: Routes) -> None:
    refuses("route_changed_meanwhile", routes.promote, "prompt", 7)
    routes.promote("prompt", 1)
    routes.registry.rollback(actor="reviewer", expected=2)
    refuses("approval_already_used", routes.promote, "prompt", 3)
    refuses("role_not_authorized", routes.registry.rollback, actor="writer", expected=3)


def test_a_result_must_be_about_this_candidate_and_this_route(routes: Routes) -> None:
    arm, other = manifest("prompt"), result(plan(candidate="repository_retrieval"))
    approval = routes.approval(arm, other)
    refuses("result_for_other_manifest", routes.registry.promote, arm, other, approval, expected=1)
    routes.promote("knowledge_retrieval", 1)
    against_base = result(plan())
    approval = routes.approval(arm, against_base)
    refuses("result_against_other_route", routes.registry.promote, arm, against_base, approval, expected=2)


def test_an_inconclusive_result_is_never_promoted(routes: Routes) -> None:
    p, arm = plan(), manifest("prompt")
    weak = compare(p, "main", runs(p, half), runs(p, half))
    refuses("result_not_useful", routes.registry.promote, arm, weak, routes.approval(arm, weak), expected=1)


def test_mock_artefacts_cannot_enter_a_real_registry() -> None:
    real = RouteRegistry(":memory:", lab(), integration=Integration.INTEGRATED, clock=FakeClock())
    refuses("mock_and_real_mixed", real.start, manifest(), reviewer="reviewer", receipt_digest=H("r"))
    refuses("route_not_started", real.serve)
