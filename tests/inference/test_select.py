"""Choosing by shown ability, trying the next route, and saying no. All evidence here is invented."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from inference import support as s
from inference.support import NOW, sha
from inference.test_routing import LATER, PROOFS, evidence, job, live, route, table

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, seal
from gefi_model.routing import capability, history, select
from gefi_model.routing.store import check_evidence

ENOUGH = capability.needed_attempts()


def refuses(reason: str, call: Any, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(Refusal) as caught:
        call(*args, **kwargs)
    assert caught.value.reason == reason


def shown(tiers: int = 3, *, profile: str = "", **changes: Any) -> Record:
    good = {"attempted": ENOUGH, "accepted": ENOUGH}
    results = {name: {str(t): good for t in range(1, tiers + 1)} for name in capability.CAPABILITIES}
    base = {
        "profile_digest": profile or sha("p"),
        "suite_digest": sha("suite"),
        "evidence_class": "measured",
        "evaluator": "evaluator",
        "proposer": "inference",
        "measured_at": "2026-12-20T00:00:00Z",
        "expires_at": LATER,
        "results": results,
    }
    return capability.build(**{**base, **changes})


EASY = {"files": 1, "changed_lines": 10, "languages": 1, "steps": 2, "context_tokens": 1000}


# Ability


def test_few_successes_show_nothing() -> None:
    assert not capability.supported(3, 3)
    assert capability.supported(ENOUGH, ENOUGH)
    assert not capability.supported(ENOUGH - 1, ENOUGH - 1)
    assert not capability.supported(70, 100)  # the observed rate equals the required one
    assert capability.supported(90, 100)


def test_a_level_needs_every_easier_level() -> None:
    good, poor = {"attempted": ENOUGH, "accepted": ENOUGH}, {"attempted": ENOUGH, "accepted": 1}
    made = shown(results={"coding": {"1": good, "2": poor, "3": good}, "reasoning": {"2": good}})
    assert [capability.level(made, name) for name in ("coding", "reasoning", "retrieval")] == [1, 0, 0]


def test_unknown_facts_make_a_task_harder() -> None:
    easy = capability.demand("typescript", EASY)
    assert (easy["tier"], easy["needs"]) == (1, {"coding": 1, "tool_use": 1})
    unknown = capability.demand("typescript", {**EASY, "files": None})
    assert (unknown["tier"], unknown["unknown"], unknown["because"]) == (3, ["files"], ["files"])
    assert capability.demand("typescript", {**EASY, "changed_lines": 61})["tier"] == 2
    refuses("demand_fact_unknown", capability.demand, "typescript", {"difficulty": 1})
    refuses("skill_unknown", capability.demand, "poetry", {})


def test_capability_profiles_are_checked() -> None:
    refuses("evaluator_is_proposer", shown, evaluator="inference")
    refuses("capability_results_unknown_field:charm", shown, results={"charm": {}})
    refuses("accepted_invalid", shown, results={"coding": {"1": {"attempted": 2, "accepted": 3}}})
    refuses("capability_window_invalid", shown, expires_at="2026-12-20T00:00:00Z")
    edited = {**shown(1), "results": shown(3)["results"]}
    refuses("record_digest_mismatch:gefi.model.capability-profile.v1", capability.validate, edited)


# Selection


def two() -> tuple[Record, Record]:
    cheap = {"typescript": evidence(microusd_per_accepted_task=1, assessment_digest=sha("a"))}
    return route("new", evidence=cheap), route("control")


def pick(demand: Record, *, small: Any = 1, large: Any = 3, item: Any = None, **options: Any) -> Record:
    new, control = two()
    known = {
        r["profile_digest"]: shown(tiers, profile=r["profile_digest"])
        for r, tiers in ((new, small), (control, large))
        if tiers is not None
    }
    given = {"capabilities": known, **options}
    return select.select(item or job(), demand, table([new, control]), live(new, control), NOW, **given)


def test_easy_work_goes_to_the_cheap_model_and_hard_work_does_not() -> None:
    easy = pick(capability.demand("typescript", EASY))
    assert (easy["status"], easy["routes"]) == ("model", ["new", "control"])
    hard = pick(capability.demand("typescript", {**EASY, "files": 9}))
    assert (hard["status"], hard["routes"]) == ("model", ["control"])
    assert hard["considered"][1]["reasons"] == ["capability:coding_1_of_3"]
    assert pick(capability.demand("typescript", EASY), max_attempts=1)["routes"] == ["new"]


def test_nothing_shown_means_abstention_with_reasons() -> None:
    demand = capability.demand("typescript", EASY)
    nothing = pick(demand, small=None, large=None)
    assert (nothing["status"], nothing["routes"], nothing["abstention"]) == ("abstain", [], ["capability:unmeasured"])
    assert pick(demand, small=0, large=0)["abstention"] == ["capability:coding_0_of_1", "capability:tool_use_0_of_1"]
    denied = pick(demand, item=job(data_class="restricted"))
    assert denied["abstention"] == ["permission:data_class"]
    old = shown(3, expires_at=NOW)
    assert "capability:evidence_expired" in capability.gaps(old, demand, NOW)
    assert "capability:evidence_synthetic" in capability.gaps(shown(evidence_class="synthetic"), demand, NOW)


def test_a_profile_of_another_model_does_not_count() -> None:
    new, control = two()
    borrowed = {r["profile_digest"]: shown(3, profile=control["profile_digest"]) for r in (new, control)}
    result = pick(capability.demand("typescript", EASY), capabilities=borrowed)
    assert result["routes"] == ["control"]
    assert result["considered"][1]["reasons"] == ["capability:for_other_profile"]


def test_a_financial_figure_never_comes_from_a_model() -> None:
    demand = capability.demand("typescript", EASY, numeric_result=True)
    done = pick(demand, calculations=["wacc"])
    assert (done["status"], done["routes"], done["calculation"]) == ("calculation", [], "wacc")
    assert pick(demand)["abstention"] == ["calculation:not_registered"]
    assert pick(demand, calculations=["a", "b"])["abstention"] == ["calculation:ambiguous"]
    refuses("demand_for_other_skill", pick, capability.demand("planning", EASY))


# Running a plan


class Host:
    def __init__(self, **outcomes: str) -> None:
        self.routes, self.outcomes, self.asked = two(), outcomes, 0
        self.snapshot, self.now = live(*self.routes), NOW
        self.known = {r["profile_digest"]: shown(3, profile=r["profile_digest"]) for r in self.routes}

    def refresh(self) -> select.Inputs:
        self.asked += 1
        return table(list(self.routes)), self.snapshot, self.now

    def choose(self, inputs: select.Inputs) -> Record:
        demand = capability.demand("typescript", EASY)
        return select.select(job(), demand, *inputs, capabilities=self.known)

    def attempt(self, name: str) -> Record:
        if name in self.outcomes:
            raise Refusal(self.outcomes[name])
        return {"by": name}

    def run(self) -> Any:
        done = select.run(self.choose, self.refresh, self.attempt)
        check_seal(done["receipt"], select.RUN_SCHEMA)
        return done["result"], done["receipt"]


def test_the_next_route_is_tried_after_a_fault_of_the_model() -> None:
    result, receipt = Host().run()
    assert (result, len(receipt["attempts"])) == ({"by": "new"}, 1)
    for reason in ("tool_call_unparsed", "transport_interrupted", "memory_pressure:warn", "model_revoked:bad"):
        result, receipt = Host(new=reason).run()
        assert (result, receipt["route_id"], receipt["status"]) == ({"by": "control"}, "control", "completed"), reason
        assert receipt["attempts"][0]["outcome"] == reason


def test_a_wrong_request_a_spent_budget_or_a_stop_ends_the_task() -> None:
    for reason, kind in (
        ("context_exceeded", "request"),
        ("budget_exhausted:calls", "budget"),
        ("cancelled", "stopped"),
        ("internal_error:KeyError", "defect"),
    ):
        result, receipt = Host(new=reason).run()
        assert (result, receipt["status"], receipt["abstention"]) == (None, "abstained", [f"stopped:{kind}"])
        assert len(receipt["attempts"]) == 1


def test_when_every_route_fails_the_task_is_abstained() -> None:
    result, receipt = Host(new="response_empty", control="response_empty").run()
    assert (result, receipt["abstention"], len(receipt["attempts"])) == (None, ["all_routes_failed"], 2)


def test_the_second_route_is_checked_again_before_use() -> None:
    host = Host(new="response_empty")
    attempt = host.attempt

    def slow(name: str) -> Record:
        host.now = LATER  # the evidence ends while the first route runs
        return attempt(name)

    host.attempt = slow  # type: ignore[method-assign]
    result, receipt = host.run()
    assert (result, host.asked) == (None, 2)
    assert "freshness:evidence_expired" in receipt["abstention"]


# Publishing


def test_a_route_offers_private_data_only_with_a_clearance() -> None:
    first = table([route("control")])
    check_evidence(first, PROOFS)
    refuses("route_clearance_missing", check_evidence, first, replace(PROOFS, clearances=()))
    check_evidence(table([route("control", data_classes=["public"])]), replace(PROOFS, clearances=()))
    wide = table([route("control", data_classes=["public", "restricted"])])
    refuses("route_clearance_missing", check_evidence, wide, PROOFS)
    short = [s.cleared(p, "internal", expires_at="2027-01-10T00:00:00Z") for p in PROOFS.profiles]
    refuses("route_evidence_outlives_clearance", check_evidence, first, replace(PROOFS, clearances=short))
    body = {k: v for k, v in PROOFS.clearances[0].items() if k != "digest"}
    other = [seal({**body, "weight_digest": sha("x")})]
    refuses("route_clearance_for_other_weights", check_evidence, first, replace(PROOFS, clearances=other))


# History and time


def past(ended: str, *, at: str = "2026-12-24T11:00:00Z", accepted: bool | None = None, count: int = 1) -> list[Record]:
    return [history.outcome(route("new")["profile_digest"], "typescript", at, ended, accepted)] * count


def test_a_route_that_keeps_failing_is_left_alone_for_a_day() -> None:
    demand = capability.demand("typescript", EASY)
    assert pick(demand, history=past("transport_interrupted", count=2))["routes"] == ["new", "control"]
    tired = pick(demand, history=past("transport_interrupted", count=3))
    assert (tired["routes"], tired["considered"][1]["reasons"]) == (["control"], ["history:failing"])
    old = past("transport_interrupted", at="2026-12-23T12:00:00Z", count=3)
    assert pick(demand, history=old)["routes"] == ["new", "control"]
    better = [*past("transport_interrupted", count=3), *past("completed", at="2026-12-24T11:30:00Z")]
    assert pick(demand, history=better)["routes"] == pick(demand, history=better[::-1])["routes"] == ["new", "control"]
    # A full host and a person's stop are not faults of the model.
    for ended in ("host_busy", "cancelled", "budget_exhausted:calls"):
        assert pick(demand, history=past(ended, count=9))["routes"] == ["new", "control"]


def test_rejected_answers_count_only_when_there_are_enough() -> None:
    demand = capability.demand("typescript", EASY)
    assert pick(demand, history=past("completed", accepted=False, count=2))["routes"] == ["new", "control"]
    poor = [*past("completed", accepted=False, count=10), *past("completed", accepted=True, count=5)]
    assert pick(demand, history=poor)["considered"][1]["reasons"] == ["history:rejected"]


def test_history_never_qualifies() -> None:
    praise = past("completed", accepted=True, count=500)
    result = pick(capability.demand("typescript", EASY), small=None, large=None, history=praise)
    assert (result["status"], result["abstention"]) == ("abstain", ["capability:unmeasured"])
    refuses("route_outcome_malformed", past, "transport_interrupted", accepted=True)


def test_a_time_limit_rules_out_slow_and_unmeasured_routes() -> None:
    demand = capability.demand("typescript", EASY)
    assert pick(demand, latency_p95_us=10**6)["routes"] == ["new", "control"]
    late = pick(demand, latency_p95_us=10**6 - 1)
    assert (late["status"], late["abstention"]) == ("abstain", ["latency:over_limit"])


def test_a_route_without_a_qualification_is_never_chosen() -> None:
    new, control = two()
    for item in (new, control):
        item["evidence"]["typescript"]["qualification_digest"] = None
        item["evidence"]["typescript"]["latency_p95_us"] = None
    known = {r["profile_digest"]: shown(3, profile=r["profile_digest"]) for r in (new, control)}
    result = select.select(
        job(),
        capability.demand("typescript", EASY),
        table([new, control]),
        live(new, control),
        NOW,
        capabilities=known,
        latency_p95_us=5,
    )
    assert result["abstention"] == ["latency:unmeasured", "skill:no_qualification"]
