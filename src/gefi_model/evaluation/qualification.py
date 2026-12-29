"""Qualification and downgrade logic, reconciled with the product's L0-L5 policy.

The shared L0-L5 scale is the only one used for a level. Two sources publish different thresholds for it, so both must
hold. See eval/protocol-v1/levels.json. Meeting criteria only makes a subject reviewable. A level exists after a
separately authenticated human decision, and this module can lower it but never raise it alone.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from . import provenance
from .canonical import EvalError, digest, identical, load, same_name
from .plan import PROTOCOL_DIR, instant
from .stats import clopper_pearson_bps, minimum_perfect_trials

LEVELS = PROTOCOL_DIR / "levels.json"


def policy() -> dict[str, Any]:
    out: dict[str, Any] = load(LEVELS)
    return out


_BY_TASK = {
    "regression": "regressions",
    "unsupported_claims": "unsupported_claims",
    "evidence_linked": "citation_accuracy",
}


def _holds_by_task(rate: dict[str, Any], limit: int, minimum: bool) -> bool:
    """Claims, citations and checks inside one task are not independent trials. The limit must therefore also hold for
    the share of tasks with any fault, which is a harder test on fewer trials."""
    measured, faulty = rate["tasks"], rate["tasks_with_a_fault"]
    interval = clopper_pearson_bps(measured - faulty if minimum else faulty, measured)
    return interval is not None and (interval[0] >= limit if minimum else interval[1] <= limit)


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
            elif (interval[0] < limit if minimum else interval[1] > limit) or (
                name in _BY_TASK and not _holds_by_task(result[_BY_TASK[name]], limit, minimum)
            ):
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


def evidence_blockers(receipt: dict[str, Any]) -> list[str]:
    """Why this receipt can support no level, whatever its score is."""
    seen = receipt["contamination"]
    facts = {
        "split_not_protected": receipt["split"] != "protected",
        "integration_mock": receipt["integration"] != "integrated",
        "evidence_class_not_supported": receipt["evidence_class"] not in ("synthetic_benchmark", "reproduced"),
        "benchmark_exposed": bool(seen["exposed"]),
        "exposure_not_checked": bool(seen["not_scanned"]),
        "evaluation_incomplete": bool(receipt["score"]["missing"]),
    }
    return [name for name, holds in facts.items() if holds]


Person = Callable[[dict[str, Any]], bool]
_CRITERIA = {"type", "criteria_digest", "by", "decided_at", "expires_at"}


def _criteria_blockers(
    decision: dict[str, Any] | None, receipt: dict[str, Any], now: str, verifier: Person | None
) -> list[str]:
    """Whether a person had accepted these criteria before the run. The criteria themselves are a public file."""
    if decision is None:
        return ["criteria_not_accepted_by_a_person"]
    if set(decision) != _CRITERIA or decision["type"] != "criteria_accepted":
        raise EvalError("criteria_decision_fields")
    if verifier is None or not verifier(decision):
        return ["criteria_decision_not_verified"]
    facts = {
        "criteria_of_another_version": decision["criteria_digest"] != digest(policy()),
        "criteria_accepted_after_the_start": instant(decision["decided_at"]) > instant(receipt["started_at"]),
        "criteria_expired": instant(now) >= instant(decision["expires_at"]),
        "criteria_accepted_by_a_participant": any(
            same_name(decision["by"], receipt[role]) for role in ("evaluator", "subject_owner")
        ),
    }
    return [name for name, holds in facts.items() if holds]


def assessment(
    receipt: dict[str, Any],
    context: provenance.Context,
    *,
    issued_at: str,
    expires_at: str,
    criteria: dict[str, Any] | None = None,
    human_verifier: Person | None = None,
) -> dict[str, Any]:
    """Assess one receipt. The receipt is verified in here, so no caller can forget it or bring an old result along.

    `criteria` is a person's decision to accept levels.json, made before the run. Without one no level is reviewable.
    """
    checked = provenance.verify(receipt, context)
    if checked["state"] != "verified":
        raise EvalError(f"receipt_{checked['state']}", ", ".join(checked["findings"] or checked["missing"]))
    if not instant(receipt["finished_at"]) <= instant(issued_at) <= instant(context.now) < instant(expires_at):
        raise EvalError("validity_window_invalid", "finished, issued, now and expired have to follow each other")
    result = receipt["score"]
    levels = level_findings(context.plan, result)
    best = None
    for row in levels:  # a level needs every level below it
        if row["state"] != "met_and_supported":
            break
        best = row["level"]
    waiting = any(s["status"] != "ready" for s in context.plan["slots"] if s["split"] == receipt["split"])
    blockers = [
        *evidence_blockers(receipt),
        *(["plan_has_blocked_slots"] if waiting else []),
        *_criteria_blockers(criteria, receipt, context.now, human_verifier),
    ]
    body = {
        "schema": "gefi.model.level-assessment.v2",
        "subject_digest": receipt["subject_digest"],
        "receipt_digest": receipt["receipt_digest"],
        "registration": receipt["registration"],
        "provenance": {k: checked[k] for k in ("state", "evaluator_source_digest", "custody_head", "open")},
        "criteria_digest": digest(policy()),
        "criteria_decision": digest(criteria) if criteria else None,
        "evaluator": receipt["evaluator"],
        "subject_owner": receipt["subject_owner"],
        "split": result["split"],
        "levels": levels,
        "blockers": blockers,
        "highest_reviewable": None if blockers else best,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "promotion_authorized": False,
    }
    return {**body, "digest": digest(body)}


def reassess(
    receipt: dict[str, Any],
    context: provenance.Context,
    *,
    criteria: dict[str, Any] | None = None,
    human_verifier: Person | None = None,
) -> Callable[[dict[str, Any]], bool]:
    """For `status`: whether an assessment is what this receipt and its evidence give today."""

    def same(item: dict[str, Any]) -> bool:
        if item.get("receipt_digest") != receipt.get("receipt_digest"):
            return False
        try:
            again = assessment(
                receipt,
                context,
                issued_at=item["issued_at"],
                expires_at=item["expires_at"],
                criteria=criteria,
                human_verifier=human_verifier,
            )
        except (EvalError, KeyError):
            return False
        return identical(again, item)

    return same


def _timely(decided_at: object, issued_at: str, expires_at: str, now: str) -> bool:
    if not isinstance(decided_at, str):
        return False
    decided = instant(decided_at)
    return instant(issued_at) <= decided <= instant(now) and decided < instant(expires_at)


# After these, only a receipt that the history has not seen yet opens the way again.
_NEEDS_NEW = ("regression_detected", "unverified_assessment_supports_less")


def status(
    subject_digest: str,
    events: list[dict[str, Any]],
    *,
    now: str,
    human_verifier: Person | None = None,
    assessment_verifier: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Replay an ordered event history into a current state.

    Events: `assessed` (an assessment), `decided` (a human decision naming one assessment digest), `revoked` (a digest)
    and `regressed` (a paired comparison that read as a regression). Unverified human decisions are ignored and named.

    `assessment_verifier` works an assessment out again from its evidence, see `reassess`. One that was not worked out
    again never raises anything, because its own digest proves only that nobody changed it since. A newer one that
    claims less than the current one still stops the subject, until an assessment of a new receipt is verified.

    A decision names its day. It holds only for the newest assessment, from the day that this was issued.

    After a regression only an assessment of a receipt that this history has not seen yet opens the way again. Each
    assessment carries at most one decision, so repeating old events restores nothing. A decision is revoked by the
    digest of its event, and a revocation that names nothing here is reported instead of dropped.
    """
    revoked = {e["digest"] for e in events if e["type"] == "revoked"}
    named = {digest(e) for e in events if e["type"] == "decided"}
    named |= {e["assessment"][key] for e in events if e["type"] == "assessed" for key in ("digest", "receipt_digest")}
    seen: set[str] = set()
    used: set[str] = set()
    current: dict[str, Any] | None = None
    level: int | None = None
    approval_expires_at: str | None = None
    suspended: str | None = None
    ignored: list[str] = ["revocation_names_nothing"] * len(revoked - named)
    reasons: list[str] = []

    def claims_less(item: dict[str, Any]) -> bool:
        if current is None or {item["digest"], item["receipt_digest"]} & revoked:
            return False
        said, has = item["highest_reviewable"], current["highest_reviewable"]
        newer = instant(item["issued_at"]) >= instant(current["issued_at"])
        return newer and has is not None and (said is None or said < has)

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
            if instant(item["issued_at"]) > instant(now):
                ignored.append("assessment_from_the_future")
                continue
            if current is not None and instant(item["issued_at"]) < instant(current["issued_at"]):
                ignored.append("assessment_older_than_current")
                continue
            if assessment_verifier is None or not assessment_verifier(item):
                ignored.append("assessment_not_verified")
                if suspended is None and claims_less(item):
                    suspended = "unverified_assessment_supports_less"
                    lower(None, suspended)
                continue
            if item["blockers"] and item["highest_reviewable"] is not None:
                raise EvalError("assessment_contradicts_itself")
            if {item["digest"], item["receipt_digest"]} & revoked:
                current, suspended = None, "evidence_revoked"
                continue
            if suspended in _NEEDS_NEW and item["receipt_digest"] in seen:
                ignored.append("assessment_not_new")
                continue
            seen.add(item["receipt_digest"])
            current, suspended = item, None
            lower(item["highest_reviewable"], "newer_assessment_supports_less")
        elif kind == "decided":
            if human_verifier is None or not human_verifier(event):
                ignored.append("human_decision_not_verified")
            elif digest(event) in revoked:
                ignored.append("decision_revoked")
            elif current is None or event["assessment_digest"] != current["digest"]:
                ignored.append("decision_not_for_newest_assessment")
            elif not _timely(event.get("decided_at"), current["issued_at"], current["expires_at"], now):
                ignored.append("decision_outside_its_time")
            elif type(event.get("level")) is not int or event["level"] < 0:
                ignored.append("decision_level_invalid")
            elif current["highest_reviewable"] is None or event["level"] > current["highest_reviewable"]:
                ignored.append("decision_exceeds_evidence")
            elif any(same_name(event["approver"], current[role]) for role in ("evaluator", "subject_owner")):
                ignored.append("approver_not_independent")
            elif suspended:
                ignored.append("new_assessment_required")
            elif current["digest"] in used:
                ignored.append("decision_already_used")
            else:
                level = event["level"]
                approval_expires_at = current["expires_at"]
                used.add(current["digest"])
        elif kind == "regressed":
            suspended = "regression_detected"
            lower(None, suspended)
        elif kind != "revoked":
            raise EvalError("event_unknown", kind)
    if (
        current is not None
        and approval_expires_at is not None
        and instant(approval_expires_at) <= instant(now) < instant(current["expires_at"])
    ):
        lower(None, "human_decision_expired")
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
