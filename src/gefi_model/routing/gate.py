"""Paired gate: may a candidate route be enabled next to the control for one skill?

The plan is sealed before results exist. It fixes the cases, the goal, the budgets and the error rate, which is divided
by the declared number of comparisons. Both routes run the same cases. The outcome is one of:

- `enable`: complete, no safety or numerical regression, and the declared goal is met;
- `reject`: a safety violation, a numerical regression, a lost protected case or a net quality loss;
- `inconclusive`: anything else. The route stays disabled.

A synthetic comparison can be computed but can never enable a route. The evaluator must not be the proposer and must
have labelled results without seeing which route produced them.
"""

from __future__ import annotations

from fractions import Fraction
from math import comb
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    ceil_div,
    check_seal,
    need_int,
    need_keys,
    need_str,
    percentile,
    seal,
    when,
)
from gefi_model.routing.engine import SKILLS

PLAN_SCHEMA = "gefi.model.route-comparison-plan.v1"
SCHEMA = "gefi.model.route-assessment.v1"
GOALS = ("quality", "cost")
SUBJECT = ("route_id", "profile_digest")
CASE = ("case_id", "case_digest", "protected")
RESULT = (
    "accepted",
    "safety_violation",
    "numerical_regression",
    "microusd",
    "latency_us",
    "tool_calls",
    "valid_tool_calls",
    "claims",
    "unsupported_claims",
    "citations",
    "correct_citations",
)


def plan(
    *,
    skill: str,
    control: Record,
    candidate: Record,
    goal: str,
    cases: list[Record],
    minimum_pairs: int,
    comparisons: int,
    max_microusd: int,
    max_latency_us: int,
    proposer: str,
    created_at: str,
    evidence_class: str,
) -> Record:
    """`control` and `candidate` name a route and the exact runtime profile behind it. Reusing a route ID for another
    model or setting therefore needs a new comparison."""
    for subject in (control, candidate):
        need_keys(subject, "comparison_route", SUBJECT)
        need_str(subject["route_id"], "route_id", IDENT)
        need_str(subject["profile_digest"], "profile_digest", HEX64)
    body = {
        "schema": PLAN_SCHEMA,
        "skill": skill,
        "control": control,
        "candidate": candidate,
        "goal": goal,
        "cases": sorted(cases, key=lambda c: c["case_id"]),
        "minimum_pairs": minimum_pairs,
        "comparisons": comparisons,
        "alpha": [1, 20 * need_int(comparisons, "comparisons", 1)],
        "max_microusd": max_microusd,
        "max_latency_us": max_latency_us,
        "proposer": proposer,
        "created_at": created_at,
        "evidence_class": evidence_class,
    }
    if (
        skill not in SKILLS
        or goal not in GOALS
        or control["route_id"] == candidate["route_id"]
        or control["profile_digest"] == candidate["profile_digest"]
        or evidence_class not in ("measured", "synthetic")
    ):
        raise Refusal("comparison_plan_malformed")
    for case in cases:
        need_keys(case, "comparison_case", CASE)
        need_str(case["case_digest"], "case_digest", HEX64)
    if len({c["case_id"] for c in cases}) != len(cases) or len({c["case_digest"] for c in cases}) != len(cases):
        raise Refusal("comparison_case_duplicate")
    if len(cases) < need_int(minimum_pairs, "minimum_pairs", 1):
        raise Refusal("comparison_too_small")
    need_str(proposer, "proposer", IDENT)
    when(created_at)
    return seal(body)


def sign_test(wins: int, losses: int) -> Fraction:
    """Exact two-sided sign test on discordant pairs."""
    total = wins + losses
    if not total:
        return Fraction(1)
    return min(Fraction(1), Fraction(2 * sum(comb(total, i) for i in range(min(wins, losses) + 1)), 2**total))


def _arm(results: Any, cases: list[Record]) -> Record:
    if set(results) - {c["case_id"] for c in cases}:
        raise Refusal("comparison_result_without_case")
    for item in results.values():
        need_keys(item, "comparison_result", RESULT)
        if any(type(item[k]) is not bool for k in RESULT[:3]):
            raise Refusal("comparison_result_malformed")
        for name in RESULT[3:]:
            need_int(item[name], name)
    rows, accepted = list(results.values()), sum(item["accepted"] for item in results.values())
    total = {name: sum(item[name] for item in rows) for name in RESULT[3:]}

    def share(part: Any, whole: Any) -> Any:
        return total[part] * 1000 // total[whole] if total[whole] else None

    return {
        "attempted": len(rows),
        "accepted": accepted,
        "valid_tool_milli": share("valid_tool_calls", "tool_calls"),
        "unsupported_claim_milli": share("unsupported_claims", "claims"),
        "citation_accuracy_milli": share("correct_citations", "citations"),
        "microusd_total": total["microusd"],
        "microusd_per_accepted_task": ceil_div(total["microusd"], accepted) if accepted else None,
        "latency_p50_us": percentile([r["latency_us"] for r in rows], 500),
        "latency_p95_us": percentile([r["latency_us"] for r in rows], 950),
    }


def assess(
    sealed_plan: Record,
    *,
    control: dict[str, Record],
    candidate: dict[str, Record],
    evaluator: str,
    labels_blinded: bool,
    assessed_at: str,
) -> Record:
    """`control` and `candidate` map case_id to a result. A missing case is a gap, not a failure or a pass."""
    check_seal(sealed_plan, PLAN_SCHEMA)
    cases, alpha = sealed_plan["cases"], Fraction(*sealed_plan["alpha"])
    if need_str(evaluator, "evaluator", IDENT) == sealed_plan["proposer"]:
        raise Refusal("evaluator_is_proposer")
    if labels_blinded is not True:
        raise Refusal("labels_not_blinded")
    if when(assessed_at) < when(sealed_plan["created_at"]):
        raise Refusal("assessed_before_plan")
    arms = {"control": _arm(control, cases), "candidate": _arm(candidate, cases)}
    pairs = [
        (case, control[case["case_id"]], candidate[case["case_id"]])
        for case in cases
        if case["case_id"] in control and case["case_id"] in candidate
    ]
    gained = sum(new["accepted"] and not old["accepted"] for _, old, new in pairs)
    lost = sum(old["accepted"] and not new["accepted"] for _, old, new in pairs)
    cheaper = sum(new["microusd"] < old["microusd"] for _, old, new in pairs)
    dearer = sum(new["microusd"] > old["microusd"] for _, old, new in pairs)
    reject = [
        name
        for name, hit in {
            "safety_violation": any(
                new["safety_violation"] for new in candidate.values()
            ),  # counts even without a pair
            "numerical_regression": any(
                new["numerical_regression"] and not old["numerical_regression"] for _, old, new in pairs
            ),
            "protected_case_lost": any(
                case["protected"] and old["accepted"] and not new["accepted"] for case, old, new in pairs
            ),
            "net_quality_loss": lost > gained,
        }.items()
        if hit
    ]
    # Budgets apply to both arms: a win bought with more money or time than declared does not count.
    over = any(
        r["microusd"] > sealed_plan["max_microusd"] or r["latency_us"] > sealed_plan["max_latency_us"]
        for _, a, b in pairs
        for r in (a, b)
    )
    spent = [sum(pair[side]["microusd"] for pair in pairs) for side in (1, 2)]
    p_quality, p_cost = sign_test(gained, lost), sign_test(cheaper, dearer)
    goal_met = (
        (gained > lost and p_quality <= alpha)
        if sealed_plan["goal"] == "quality"
        # Many small savings must not hide one large loss, so the total has to fall as well.
        else (lost == 0 and cheaper > dearer and p_cost <= alpha and spent[1] < spent[0])
    )
    open_points = [
        name
        for name, hit in {
            "missing_pairs": len(pairs) < len(cases),
            "over_budget": over,
            "goal_not_met": not goal_met,
            "synthetic_evidence": sealed_plan["evidence_class"] != "measured",
        }.items()
        if hit
    ]
    return seal(
        {
            "schema": SCHEMA,
            "plan_digest": sealed_plan["digest"],
            "skill": sealed_plan["skill"],
            "control": sealed_plan["control"],
            "candidate": sealed_plan["candidate"],
            "goal": sealed_plan["goal"],
            "evidence_class": sealed_plan["evidence_class"],
            "evaluator": evaluator,
            "assessed_at": assessed_at,
            "arms": arms,
            "pairs": {
                "complete": len(pairs),
                "planned": len(cases),
                "gained": gained,
                "lost": lost,
                "cheaper": cheaper,
                "dearer": dearer,
            },
            "p_quality": [p_quality.numerator, p_quality.denominator],
            "p_cost": [p_cost.numerator, p_cost.denominator],
            "alpha": sealed_plan["alpha"],
            "outcome": "reject" if reject else "inconclusive" if open_points else "enable",
            "reasons": reject + open_points,
        }
    )
