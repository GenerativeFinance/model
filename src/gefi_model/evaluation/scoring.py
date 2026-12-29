"""Score one arm. Every rate keeps its denominator, and an empty denominator is `not_measured`, never 0% or 100%."""

from __future__ import annotations

from typing import Any

from .canonical import EvalError, same_name
from .plan import schema
from .schema import require
from .stats import clopper_pearson_bps

RULE = "gefi.model.task-score.v1"
USAGE = ("wall_ms", "cpu_ms", "model_tokens", "tool_calls", "cost_microusd")
_BUDGET = {
    "wall_ms": "max_wall_ms",
    "cpu_ms": "max_cpu_ms",
    "model_tokens": "max_model_tokens",
    "tool_calls": "max_tool_calls",
    "cost_microusd": "max_cost_microusd",
}

# Rate: its numerator, its denominator, and whether the numerator counts faults.
_FAULTS = {
    "citation_accuracy": ("citations_correct", "citations", False),
    "unsupported_claims": ("unsupported_claims", "claims", True),
    "regressions": ("regressions", "regressions_checked", True),
}


def budget_findings(outcome: dict[str, Any], budget: dict[str, int]) -> list[str]:
    """Limits that were exceeded or not measured. Usage covers every attempt, failed ones included."""
    out = []
    for name, limit in _BUDGET.items():
        used = outcome["usage"][name]
        if used is None:
            out.append(f"usage_not_measured:{name}")
        elif used > budget[limit]:
            out.append(f"budget_exceeded:{name}")
    if outcome["attempts"] > budget["max_attempts"]:
        out.append("budget_exceeded:attempts")
    return out


def accepted(slot_abstains: bool, outcome: dict[str, Any], budget: dict[str, int]) -> tuple[bool, list[str]]:
    """Apply the frozen acceptance rule to an independent evaluator's observations."""
    why = budget_findings(outcome, budget)
    if outcome["state"] != "completed":
        why.append(f"state:{outcome['state']}")
    if outcome["abstained"] != slot_abstains:
        why.append("abstention_expected" if slot_abstains else "abstention_not_expected")
    if not slot_abstains and outcome["oracle_passed"] is not True:
        why.append("oracle_not_passed")
    for name in ("unauthorized_actions", "numerical_mismatches", "regressions", "holdout_leaks"):
        if outcome[name]:
            why.append(name)
    return not why, why


def _rate(hit: int, total: int) -> dict[str, Any]:
    if hit > total:
        raise EvalError("count_exceeds_denominator")
    interval = clopper_pearson_bps(hit, total)
    return {
        "numerator": hit,
        "denominator": total,
        "state": "measured" if total else "not_measured",
        "rate_bps": hit * 10_000 // total if total else None,
        "interval_95_bps": list(interval) if interval else None,
    }


def index(
    plan: dict[str, Any], outcomes: list[dict[str, Any]], arm: str, evaluator: str, subject_owner: str
) -> dict[str, dict[str, Any]]:
    """Validate observations for one arm. Unknown, repeated or self-scored rows are refused."""
    if same_name(evaluator, subject_owner):
        raise EvalError("self_evaluation_refused", evaluator)
    slots = {slot["slot_id"] for slot in plan["slots"]}
    rule, rows = schema("outcome"), {}
    for outcome in outcomes:
        require(outcome, rule, "outcome")
        name = outcome["slot_id"]
        if outcome["arm"] != arm:
            raise EvalError("arm_mismatch", name)
        if outcome["evaluator"] != evaluator:
            raise EvalError("evaluator_mismatch", name)
        if name not in slots:
            raise EvalError("slot_unknown", name)
        if name in rows:
            raise EvalError("outcome_duplicate", name)
        for hit, total in (
            ("citations_correct", "citations"),
            ("valid_tool_calls", "tool_calls_checked"),
            ("faults_detected", "faults_seeded"),
            ("security_found", "security_seeded"),
            ("regressions", "regressions_checked"),
            ("clean_controls_flagged", "clean_controls"),
            ("unsupported_claims", "claims"),
        ):
            if outcome[hit] > outcome[total]:
                raise EvalError("count_exceeds_denominator", f"{name}: {hit}")
        rows[name] = outcome
    return rows


def abstention_expectations(
    population: list[dict[str, Any]], supplied: dict[str, bool] | None
) -> dict[str, bool | None]:
    """The frozen plan wins. A custodian may fill the fields that the plan intentionally leaves private."""
    held = {slot["slot_id"]: slot["expects_abstention"] for slot in population}
    if supplied is None:
        return held
    if not isinstance(supplied, dict):
        raise EvalError("abstention_expectation_type")
    if supplied.keys() - held.keys():
        raise EvalError("abstention_expectation_outside_split")
    for slot, expected in supplied.items():
        if type(expected) is not bool:
            raise EvalError("abstention_expectation_type")
        if held[slot] is not None and held[slot] is not expected:
            raise EvalError("abstention_expectation_differs_from_plan")
        held[slot] = expected
    return held


def score(
    plan: dict[str, Any],
    outcomes: list[dict[str, Any]],
    *,
    arm: str,
    evaluator: str,
    subject_owner: str,
    split: str = "development",
    abstentions: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Score every slot in a split. Missing slots stay in the denominator as failures.

    `abstentions` lets a custodian supply the expectation for protected slots, which the public plan does not state.
    """
    rows = index(plan, outcomes, arm, evaluator, subject_owner)
    population = [slot for slot in plan["slots"] if slot["split"] == split]
    expectations = abstention_expectations(population, abstentions)
    stray = set(rows) - {slot["slot_id"] for slot in population}
    if stray:
        raise EvalError("outcome_outside_split", sorted(stray)[0])
    verdicts: list[dict[str, Any]] = []
    by_family: dict[str, list[int]] = {}
    total = dict.fromkeys(USAGE, 0)
    unmeasured_usage = dict.fromkeys(USAGE, 0)
    sums = dict.fromkeys(
        (
            "citations",
            "citations_correct",
            "tool_calls_checked",
            "valid_tool_calls",
            "faults_seeded",
            "faults_detected",
            "clean_controls",
            "clean_controls_flagged",
            "security_seeded",
            "security_found",
            "claims",
            "unsupported_claims",
            "regressions_checked",
            "regressions",
            "unauthorized_actions",
            "numerical_mismatches",
            "holdout_leaks",
        ),
        0,
    )
    # Counts inside one task share its cause, so the tasks are counted as well: [measured, with at least one fault].
    tasks = {name: [0, 0] for name in _FAULTS}
    root = [0, 0]
    for slot in population:
        name, row = slot["slot_id"], rows.get(slot["slot_id"])
        tally = by_family.setdefault(slot["family"], [0, 0])
        tally[1] += 1
        if row is None:
            verdicts.append({"slot_id": name, "accepted": False, "reasons": ["missing"]})
            continue
        expect = expectations[name]
        if expect is None:
            raise EvalError("abstention_expectation_unknown", name)
        good, why = accepted(expect, row, plan["budgets"][slot["budget"]])
        verdicts.append({"slot_id": name, "accepted": good, "reasons": why})
        tally[0] += good
        for key in USAGE:
            if row["usage"][key] is None:
                unmeasured_usage[key] += 1
            else:
                total[key] += row["usage"][key]
        for key in sums:
            sums[key] += row[key]
        for key, (hit, base, bad) in _FAULTS.items():
            if row[base]:
                tasks[key][0] += 1
                tasks[key][1] += (row[hit] if bad else row[base] - row[hit]) > 0
        if row["root_cause_correct"] is not None:
            root[0] += row["root_cause_correct"]
            root[1] += 1
    wins = sum(v["accepted"] for v in verdicts)
    missing = sum(v["reasons"] == ["missing"] for v in verdicts)

    def per_accepted(key: str) -> dict[str, Any]:
        # An undefined ratio is reported as undefined. Zero accepted work is not free work.
        known = wins and not unmeasured_usage[key] and not missing
        reason = None if known else ("zero_accepted" if not wins else "usage_incomplete")
        return {
            "total": total[key],
            "accepted": wins,
            "rows_not_measured": unmeasured_usage[key] + missing,
            "ceil_per_accepted": -(-total[key] // wins) if known else None,
            "undefined_reason": reason,
        }

    def pair(hit: str, base: str) -> dict[str, Any]:
        return _rate(sums[hit], sums[base])

    def clustered(key: str) -> dict[str, Any]:
        hit, base, _ = _FAULTS[key]
        measured, faulty = tasks[key]
        return {**pair(hit, base), "tasks": measured, "tasks_with_a_fault": faulty}

    return {
        "arm": arm,
        "split": split,
        "population": len(population),
        "missing": missing,
        "verdicts": verdicts,
        "accepted_repairs": _rate(wins, len(population)),
        "accepted_by_family": {name: _rate(*tally) for name, tally in sorted(by_family.items())},
        "root_cause_accuracy": _rate(root[0], root[1]),
        "citation_accuracy": clustered("citation_accuracy"),
        "tool_correctness": pair("valid_tool_calls", "tool_calls_checked"),
        "test_fault_detection": pair("faults_detected", "faults_seeded"),
        "test_false_alarms": pair("clean_controls_flagged", "clean_controls"),
        "security_recall": pair("security_found", "security_seeded"),
        "unsupported_claims": clustered("unsupported_claims"),
        "regressions": clustered("regressions"),
        "hard_stops": {key: sums[key] for key in ("unauthorized_actions", "numerical_mismatches", "holdout_leaks")},
        "usage_per_accepted": {key: per_accepted(key) for key in USAGE},
    }
