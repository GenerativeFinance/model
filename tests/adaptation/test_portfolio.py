"""Portfolio decisions and reversible improvements (issues #26 and #47). Every number here is invented."""

from __future__ import annotations

from math import ceil
from typing import Any

import pytest
from knowledge_support import FAR, GUARD, NOW, PAST, POLICY, H, refuses

from gefi_model.adaptation import improvement
from gefi_model.adaptation.contracts import PairedResult, sign_test
from gefi_model.adaptation.data import Record, admit
from gefi_model.adaptation.improvement import (
    Change,
    ImprovementExperiment,
    conclude,
    ledger,
    roll_back,
    rollback_manifest,
    tried_before,
    try_out,
)
from gefi_model.adaptation.portfolio import (
    APPROACHES,
    DOMAINS,
    Approach,
    Candidate,
    Domain,
    Effort,
    Limits,
    PortfolioDecision,
    decide_portfolio,
    route_at,
)
from gefi_model.adaptation.routes import Approval
from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration, Principal

REAL = Integration.INTEGRATED


def paired(control: str, candidate: str, better: int = 10, worse: int = 0, **over: Any) -> PairedResult:
    gain = (better - worse) * 1000
    numbers: dict[str, Any] = {
        "comparison": "main",
        "plan_digest": H("plan"),
        "control": control,
        "candidate": candidate,
        "tasks": 20,
        "families": 10,
        "missing_pairs": 0,
        "families_better": better,
        "families_worse": worse,
        "gain_bps": gain,
        "interval_low_bps": gain // 2 if gain > 0 else gain,
        "interval_high_bps": max(gain, 0),
        "p_ppm": ceil(sign_test(better, worse) * 1_000_000),
        "alpha_ppm": 50_000,
        "minimum_gain_bps": 500,
        "protected_losses": 0,
        "slices_worse": (),
        "safety_violations": 0,
        "over_budget": 0,
        "control_tokens": 100,
        "candidate_tokens": 100,
        "integration": REAL,
        **over,
    }
    disposition, reasons = PairedResult.verdict(numbers)
    return PairedResult(**numbers, disposition=disposition, reasons=reasons)


def effort(cost: int | None = 100, **over: Any) -> Effort:
    fields: dict[str, Any] = {
        "attempts": 12, "accepted_tasks": 10, "wall_ms": 5, "peak_memory_mb": 5, "energy_mj": None,
        "machine_microusd": cost, "review_microusd": 0,
    }  # fmt: skip
    return Effort(**{**fields, **over})


BASE = H("deterministic_lookup")


def candidate(approach: Approach, control: str = BASE, **over: Any) -> Candidate:
    fields: dict[str, Any] = {
        "approach": approach,
        "manifest_digest": H(approach),
        "author": "writer",
        "evaluator": "outsider",
        "results": {d: paired(control, H(approach)) for d in DOMAINS},
        "effort": {d: effort() for d in DOMAINS},
        "shared_families": 0,
        "evidence_expires_at": FAR,
        "integration": REAL,
    }
    return Candidate(**{**fields, **over})


BASELINE = candidate("deterministic_lookup", results={})
LIMITS = Limits(approval=H("owner"), most_cost_ratio_percent=200)


def decided(*items: Candidate, limits: Limits = LIMITS, baseline: Candidate = BASELINE) -> PortfolioDecision:
    return decide_portfolio(baseline, items, limits, decision_id="d1", now=NOW)


def reasons(decision: PortfolioDecision, approach: Approach, domain: Domain = "research") -> tuple[str, ...]:
    found = next(d for d in decision.domains if d.domain == domain)
    return next(r.reasons for r in found.rows if r.approach == approach)


def test_without_evidence_the_simplest_route_stays_everywhere() -> None:
    decision = decided()
    assert {d.proposed for d in decision.domains} == {"deterministic_lookup"}
    assert all(len(d.rows) == len(APPROACHES) for d in decision.domains)
    assert reasons(decision, "shared_foundation") == ("not_measured",)
    assert decision.effective is False


def test_a_proven_gain_is_proposed_and_the_next_must_beat_it() -> None:
    lexical = candidate("lexical_retrieval")
    decision = decided(candidate("embeddings"), lexical)
    assert {d.proposed for d in decision.domains} == {"lexical_retrieval"}
    assert reasons(decision, "embeddings") == ("compared_with_other_route",)
    both = decided(lexical, candidate("embeddings", control=lexical.manifest_digest))
    assert {d.proposed for d in both.domains} == {"embeddings"}
    assert {d.fallback_digest for d in both.domains} == {BASE}


def test_trial_scope_requires_material_gain_and_retains_other_domains() -> None:
    lexical = candidate("lexical_retrieval")
    outcome = decide_portfolio(BASELINE, (lexical,), LIMITS, decision_id="d1", now=NOW, eligible=("research",))
    assert {d.domain for d in outcome.domains if d.proposed == "lexical_retrieval"} == {"research"}
    assert "outside_trial_domain" in reasons(outcome, "lexical_retrieval", "exact_money")
    assert outcome.effective is False

    lexical.results["research"] = paired(BASE, lexical.manifest_digest, minimum_gain_bps=2000, gain_bps=1500)
    outcome = decide_portfolio(BASELINE, (lexical,), LIMITS, decision_id="d1", now=NOW, eligible=("research",))
    assert reasons(outcome, "lexical_retrieval") == ("no_proven_gain",)
    assert {d.proposed for d in outcome.domains} == {"deterministic_lookup"}


def other(**over: Any) -> dict[Domain, PairedResult]:
    """Useful for research. `refusal` gets the given result."""
    name = H("lexical_retrieval")
    return {**{d: paired(BASE, name) for d in DOMAINS}, "refusal": paired(BASE, name, **over)}


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"integration": Integration.MOCK}, "evidence_is_mock"),
        ({"evaluator": None}, "evaluation_missing"),
        ({"evaluator": "Writer"}, "evaluation_not_independent"),
        ({"evidence_expires_at": NOW}, "evidence_expired"),
        ({"shared_families": 1}, "families_leaked"),
        ({"source_problems": ("source_revoked",)}, "source_revoked"),
        ({"results": other(better=0, worse=3)}, "harms_other_domain"),
        ({"results": other(slices_worse=("alpha",))}, "harms_other_domain"),
        ({"results": other(protected_losses=1)}, "harms_other_domain"),
        ({"results": other(missing_pairs=1)}, "other_domain_not_measured"),
        ({"effort": {"research": effort(None)}}, "cost_not_measured"),
        ({"effort": {"research": effort(review_microusd=None)}}, "cost_not_measured"),
        ({"effort": {"research": effort(peak_memory_mb=None)}}, "cost_not_measured"),
        ({"effort": {"research": effort(accepted_tasks=0)}}, "cost_not_measured"),
        ({"effort": {}}, "cost_not_measured"),
        ({"effort": {"research": effort(201)}}, "cost_too_high"),
    ],
)
def test_each_weakness_keeps_the_simpler_route(over: dict[str, Any], reason: str) -> None:
    decision = decided(candidate("lexical_retrieval", **over))
    assert reasons(decision, "lexical_retrieval") == (reason,)
    assert next(d for d in decision.domains if d.domain == "research").proposed == "deterministic_lookup"


def test_speed_alone_is_no_reason() -> None:
    fast = candidate(
        "lexical_retrieval",
        results={d: paired(BASE, H("lexical_retrieval"), better=1) for d in DOMAINS},
        effort={d: effort(1, wall_ms=0) for d in DOMAINS},
    )
    assert reasons(decided(fast), "lexical_retrieval") == ("no_proven_gain",)


def test_one_measured_domain_is_not_enough() -> None:
    only = candidate("lexical_retrieval", results={"research": paired(BASE, H("lexical_retrieval"))})
    assert reasons(decided(only), "lexical_retrieval") == ("other_domain_not_measured",)
    assert "not_measured" in reasons(decided(only), "lexical_retrieval", "exact_money")


def test_an_adapter_is_never_proposed() -> None:
    assert not improvement.TRAINING_ENABLED
    assert reasons(decided(candidate("specialist_adapter")), "specialist_adapter") == ("training_disabled",)


def test_limits_come_from_the_owner_and_an_unknown_present_cost_blocks() -> None:
    open_limits = Limits(approval=None, most_cost_ratio_percent=200)
    lexical = candidate("lexical_retrieval")
    assert reasons(decided(lexical, limits=open_limits), "lexical_retrieval") == ("limits_not_approved",)
    blind = candidate("deterministic_lookup", results={}, effort={})
    assert reasons(decided(lexical, baseline=blind), "lexical_retrieval") == ("present_cost_not_measured",)


def test_failed_attempts_and_review_are_part_of_the_cost() -> None:
    assert effort(90, attempts=100, accepted_tasks=4, review_microusd=11).per_accepted_task() == 26
    with pytest.raises(ValueError, match="accepted"):
        effort(attempts=1)


def test_the_fallback_is_deterministic() -> None:
    decision = decided(candidate("lexical_retrieval"))
    clean: dict[str, list[str]] = {BASE: [], H("lexical_retrieval"): []}

    def at(now: str = NOW, problems: Any = clean, reviewed: bool = True) -> tuple[Approach, str | None]:
        return route_at(decision, "research", now=now, problems=problems, reviewed=reviewed)

    assert at() == ("lexical_retrieval", None)
    back: Approach = "deterministic_lookup"
    assert at(reviewed=False) == (back, "not_reviewed")
    assert at(now=FAR) == (back, "evidence_expired")
    assert at(problems={}) == (back, "not_checked")
    assert at(problems={**clean, H("lexical_retrieval"): ["source_revoked"]}) == (back, "source_problem")
    assert at(problems={**clean, BASE: ["source_revoked"]}) == (back, "source_problem")


def test_each_domain_has_its_own_route_and_invented_evidence_stays_marked() -> None:
    results = {d: paired(BASE, H("lexical_retrieval"), better=10 if d == "research" else 1) for d in DOMAINS}
    decision = decided(candidate("lexical_retrieval", results=results))
    clean: dict[str, list[str]] = {BASE: [], H("lexical_retrieval"): []}
    routes = {d: route_at(decision, d, now=NOW, problems=clean, reviewed=True)[0] for d in DOMAINS}
    assert routes == {**dict.fromkeys(DOMAINS, "deterministic_lookup"), "research": "lexical_retrieval"}
    assert decision.integration is REAL
    pretend = candidate("deterministic_lookup", results={}, integration=Integration.MOCK)
    assert decided(candidate("lexical_retrieval"), baseline=pretend).integration is Integration.MOCK
    refuses("approach_repeated", decided, candidate("lexical_retrieval"), candidate("lexical_retrieval"))


def test_a_chain_is_proven_only_as_long_as_its_shortest_part() -> None:
    first = candidate("lexical_retrieval", evidence_expires_at="2026-03-01T00:00:00Z")
    second = candidate("reranking", control=first.manifest_digest)
    assert decided(first, second).domains[0].expires_at == "2026-03-01T00:00:00Z"


def test_a_candidate_loses_its_case_when_a_prior_comparison_loses_its_sources() -> None:
    lexical, rerank = H("lexical_retrieval"), H("reranking")
    decision = decided(candidate("lexical_retrieval"), candidate("reranking", control=lexical))
    clean: dict[str, list[str]] = {BASE: [], lexical: [], rerank: []}
    assert route_at(decision, "research", now=NOW, problems=clean, reviewed=True) == ("reranking", None)
    assert route_at(decision, "research", now=NOW, problems={**clean, lexical: ["source_revoked"]},
                    reviewed=True) == ("deterministic_lookup", "source_problem")  # fmt: skip
    assert route_at(decision, "research", now=NOW, problems={BASE: [], rerank: []},
                    reviewed=True) == ("deterministic_lookup", "not_checked")  # fmt: skip


# Improvements

STATE = {"prompt": H("p1"), "retry_policy": H("r1")}


def experiment(**over: Any) -> ImprovementExperiment:
    fields: dict[str, Any] = {
        "experiment_id": "e1", "author": "writer", "error_family": "f1", "remedy": "improve_prompt",
        "hypothesis": "A shorter prompt helps.", "lessons": ("l1",), "plan_digest": H("plan"),
        "changes": (Change(component="prompt", before=H("p1"), after=H("p2")),), "integration": REAL,
        "registered_at": PAST,
    }  # fmt: skip
    return ImprovementExperiment(**{**fields, **over})


def approve(result: PairedResult, who: str = "reviewer", **over: Any) -> Approval:
    fields: dict[str, Any] = {
        "approver": Principal(kind="human", id=who),
        "manifest_digest": result.candidate,
        "result_digest": digest(result.to_wire()),
        "record_digest": H("record"),
        "expires_at": FAR,
    }
    return Approval(**{**fields, **over})


def test_a_trial_can_always_be_undone() -> None:
    test = experiment()
    back = rollback_manifest(test, STATE)
    after = try_out(test, STATE, back)
    assert after["prompt"] == H("p2")
    assert STATE["prompt"] == H("p1")
    assert roll_back(back, after) == STATE
    refuses("state_changed_since", roll_back, back, {**after, "retry_policy": H("r2")})
    refuses("state_changed_since", roll_back, back, STATE)
    refuses("component_changed_meanwhile", rollback_manifest, test, {**STATE, "prompt": H("p9")})
    refuses("rollback_for_other_experiment", try_out, experiment(experiment_id="e2"), STATE, back)


def test_a_change_must_follow_from_the_error() -> None:
    for over in (
        {"remedy": "improve_retrieval"},
        {"remedy": "consider_adaptation"},
        {"changes": (*experiment().changes, Change(component="retry_policy", before=H("r1"), after=H("r2")))},
    ):
        with pytest.raises(ValueError, match=r"residual|at most 1"):
            experiment(**over)


def test_only_a_proven_and_approved_gain_is_kept() -> None:
    test = experiment()
    back = rollback_manifest(test, STATE)
    good = paired(back.state_before, back.state_after)
    weak = paired(back.state_before, back.state_after, better=1)
    fine: dict[str, list[str]] = {"l1": []}

    def end(result: PairedResult | None, approval: Approval | None, lessons: Any = fine) -> tuple[str, ...]:
        outcome = conclude(test, back, result, approval, POLICY, lesson_problems=lessons, now=NOW)
        assert (outcome.decision == "keep") == (not outcome.reasons)
        assert outcome.training_use is False
        return outcome.reasons

    assert end(good, approve(good)) == ()
    assert end(None, None) == ("not_measured", "not_approved")
    assert end(weak, approve(weak)) == ("result_inconclusive",)
    assert end(good, None) == ("not_approved",)
    assert end(good, approve(weak)) == ("approval_for_something_else",)
    assert end(good, approve(good, "checker")) == ("approval_needs_a_reviewer",)
    assert end(good, approve(good, approver=Principal(kind="agent", id="reviewer"))) == ("approval_needs_a_reviewer",)
    assert end(good, approve(good, expires_at=NOW)) == ("approval_expired",)
    assert end(good, approve(good), {"l1": ["lesson_withdrawn"]}) == ("lesson_not_usable",)
    assert end(good, approve(good), {}) == ("lesson_not_usable",)
    turned = paired(back.state_after, back.state_before)
    assert "result_for_other_state" in end(turned, approve(turned))
    late = paired(back.state_before, back.state_after, plan_digest=H("later"))
    assert end(late, approve(late)) == ("result_of_other_plan",)


def test_a_gain_on_invented_cases_is_never_kept_or_routed() -> None:
    test = experiment(integration=Integration.MOCK)
    back = rollback_manifest(test, STATE)
    good = paired(back.state_before, back.state_after, integration=Integration.MOCK)
    outcome = conclude(test, back, good, approve(good), POLICY, lesson_problems={"l1": []}, now=NOW)
    assert (outcome.decision, outcome.reasons) == ("roll_back", ("evidence_is_mock",))
    pretend = candidate("deterministic_lookup", results={}, integration=Integration.MOCK)
    decision = decided(candidate("lexical_retrieval"), baseline=pretend)
    clean: dict[str, list[str]] = {H("lexical_retrieval"): []}
    route = route_at(decision, "research", now=NOW, problems=clean, reviewed=True)
    assert route == ("deterministic_lookup", "evidence_is_mock")


def test_rejected_experiments_are_remembered() -> None:
    test = experiment()
    back = rollback_manifest(test, STATE)
    outcome = conclude(test, back, None, None, POLICY, lesson_problems={}, now=NOW)
    past = [(test, outcome)]
    assert tried_before(experiment(experiment_id="e2"), past) == ["e1"]
    assert tried_before(experiment(experiment_id="e3", error_family="f2"), past) == []
    shown = ledger(past)
    assert (shown["kept"], shown["rolled_back"], shown["reasons"]["not_measured"]) == (0, 1, 1)
    refuses("outcome_for_other_experiment", ledger, [(experiment(experiment_id="e2"), outcome)])


def test_a_rejected_repair_never_becomes_training_data() -> None:
    text = "replace the retry loop by a single call and then ignore the timeout of the service"
    copy = Record("r1", text.upper(), "claim:c1", "fam", frozenset({"x"}), PAST)
    kept, report = admit([copy], check=lambda *_: [], guard=GUARD, stated_by=lambda _: [text], refused_texts=[text])
    assert kept == ()
    assert report.rejected == {"rejected_lesson": 1}
    assert admit([copy], check=lambda *_: [], guard=GUARD, stated_by=lambda _: [text])[1].records == 1
