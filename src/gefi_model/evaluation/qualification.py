"""Qualification and downgrade logic, reconciled with the product's L0-L5 policy.

The shared L0-L5 scale is the only one used for a level. Two sources publish different thresholds for it, so both must
hold. See eval/protocol-v1/levels.json. Meeting criteria only makes a subject reviewable. A level exists after a
separately authenticated human decision, and this module can lower it but never raise it alone.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from .canonical import EvalError, digest, load
from .plan import PROTOCOL_DIR, instant
from .stats import clopper_pearson_bps, minimum_perfect_trials

LEVELS = PROTOCOL_DIR / "levels.json"


def policy() -> dict[str, Any]:
    out: dict[str, Any] = load(LEVELS)
    return out


def level_findings(
    plan: dict[str, Any], result: dict[str, Any], rules: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """For each level: which criteria fail, and which pass only as a point estimate."""
    rules = rules or policy()
    mapping = rules["family_to_product_category"]
    family = {slot["slot_id"]: slot["family"] for slot in plan["slots"]}
    counted = [v for v in result["verdicts"] if mapping[family[v["slot_id"]]] is not None]
    size: Counter[str] = Counter(mapping[family[v["slot_id"]]] for v in counted)
    wins: Counter[str] = Counter(mapping[family[v["slot_id"]]] for v in counted if v["accepted"])
    measured = {
        "success": (sum(wins.values()), len(counted), True),
        "regression": (result["regressions"]["numerator"], result["regressions"]["denominator"], False),
        "unsupported_claims": (
            result["unsupported_claims"]["numerator"],
            result["unsupported_claims"]["denominator"],
            False,
        ),
        "evidence_linked": (result["citation_accuracy"]["numerator"], result["citation_accuracy"]["denominator"], True),
    }
    out = []
    for gate in rules["product_gates"]:
        findings, weak = [], []
        if len(counted) < gate["minimum_cases"]:
            findings.append("case_population_below_minimum")
        for category in gate["categories"]:
            if size[category] < rules["category_minimum"][category]:
                findings.append(f"category_too_small:{category}")
            elif not wins[category]:
                findings.append(f"category_without_success:{category}")
        if result["missing"]:
            findings.append("observations_missing")
        findings += [f"hard_stop:{name}" for name, value in result["hard_stops"].items() if value]
        for name, (hit, total, minimum) in measured.items():
            limit = gate["thresholds_bps"][name]
            interval = clopper_pearson_bps(hit, total)
            if interval is None:
                findings.append(f"not_measured:{name}")
            elif (hit * 10_000 < limit * total) if minimum else (hit * 10_000 > limit * total):
                findings.append(f"criterion_not_met:{name}")
            elif interval[0] < limit if minimum else interval[1] > limit:
                weak.append(name)
        out.append(
            {
                "level": gate["level"],
                "findings": findings,
                "point_estimate_only": weak,
                "state": "criteria_not_met" if findings else ("met_not_supported" if weak else "met_and_supported"),
            }
        )
    return out


def sample_requirements(rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Fewest all-success tasks for the 95% interval to clear each level's success threshold."""
    return [
        {
            "level": g["level"],
            "threshold_bps": g["thresholds_bps"]["success"],
            "policy_minimum": g["minimum_cases"],
            "statistical_minimum": minimum_perfect_trials(g["thresholds_bps"]["success"]),
        }
        for g in (rules or policy())["product_gates"]
    ]


def assessment(
    plan: dict[str, Any],
    result: dict[str, Any],
    *,
    subject_digest: str,
    receipt_digest: str,
    issued_at: str,
    expires_at: str,
) -> dict[str, Any]:
    if instant(expires_at) <= instant(issued_at):
        raise EvalError("validity_window_invalid")
    levels = level_findings(plan, result)
    best = None
    for row in levels:  # a level needs every level below it
        if row["state"] != "met_and_supported":
            break
        best = row["level"]
    body = {
        "schema": "gefi.model.level-assessment.v1",
        "subject_digest": subject_digest,
        "receipt_digest": receipt_digest,
        "split": result["split"],
        "levels": levels,
        "highest_reviewable": best if result["split"] == "protected" else None,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "promotion_authorized": False,
    }
    return {**body, "digest": digest(body)}


def status(
    subject_digest: str,
    events: list[dict[str, Any]],
    *,
    now: str,
    human_verifier: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Replay an ordered event history into a current state.

    Events: `assessed` (an assessment), `decided` (a human decision naming one assessment digest), `revoked` (a digest)
    and `regressed` (a paired comparison that read as a regression). Unverified human decisions are ignored and named.
    """
    revoked = {e["digest"] for e in events if e["type"] == "revoked"}
    current: dict[str, Any] | None = None
    level: int | None = None
    suspended: str | None = None
    ignored: list[str] = []
    reasons: list[str] = []

    def lower(to: int | None, why: str) -> None:
        nonlocal level
        if level is not None and (to is None or to < level):
            level = to
            reasons.append(why)

    for event in events:
        kind = event["type"]
        if kind == "assessed":
            item = event["assessment"]
            if item["digest"] != digest({k: v for k, v in item.items() if k != "digest"}):
                raise EvalError("assessment_digest_mismatch")
            if item["subject_digest"] != subject_digest:
                ignored.append("assessment_for_other_configuration")
                continue
            if {item["digest"], item["receipt_digest"]} & revoked:
                current, suspended = None, "evidence_revoked"
                continue
            current, suspended = item, None
            lower(item["highest_reviewable"], "newer_assessment_supports_less")
        elif kind == "decided":
            if human_verifier is None or not human_verifier(event):
                ignored.append("human_decision_not_verified")
            elif current is None or event["assessment_digest"] != current["digest"]:
                ignored.append("decision_not_for_newest_assessment")
            elif current["highest_reviewable"] is None or event["level"] > current["highest_reviewable"]:
                ignored.append("decision_exceeds_evidence")
            elif event["approver"] in (event["evaluator"], event["subject_owner"]):
                ignored.append("approver_not_independent")
            elif suspended:
                ignored.append("new_assessment_required")
            else:
                level = event["level"]
        elif kind == "regressed":
            suspended = "regression_detected"
            lower(None, suspended)
        elif kind != "revoked":
            raise EvalError("event_unknown", kind)
    if suspended:
        lower(None, suspended)
        state = "suspended"
    elif current is None:
        state = "unmeasured"
    elif instant(now) >= instant(current["expires_at"]):
        lower(None, "evidence_expired")
        state = "expired"
    elif level is not None:
        state = "qualified"
    elif current["highest_reviewable"] is None:
        state = "criteria_not_met"
    else:
        state = "criteria_met_for_review"
    return {"subject_digest": subject_digest, "state": state, "level": level, "downgrades": reasons, "ignored": ignored}
