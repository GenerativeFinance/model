"""The 48-slot benchmark plan: loading, registration rules and split hygiene."""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import PROTOCOL
from .canonical import EvalError, digest, load
from .schema import require

ROOT = Path(__file__).resolve().parents[3]
PROTOCOL_DIR = ROOT / "eval" / "protocol-v1"
FAMILIES = ("navigation", "reproduction", "patch", "review_security", "numerical", "ci_diagnosis")
SLOTS_PER_FAMILY = 8
# A protected slot in this public file may not carry anything that narrows down its content.
_DISCLOSING = (
    "title",
    "failure_family",
    "lineage",
    "reference",
    "base_sha",
    "fix_sha",
    "language",
    "difficulty",
    "expects_abstention",
    "fail_to_pass",
)


def schema(name: str) -> dict[str, Any]:
    out: dict[str, Any] = load(PROTOCOL_DIR / "schemas" / f"{name}.v1.schema.json")
    return out


def load_plan(path: Path | None = None) -> dict[str, Any]:
    plan: dict[str, Any] = load(path or PROTOCOL_DIR / "plan.json")
    check_plan(plan)
    return plan


def instant(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise EvalError("timestamp_invalid", text) from None


def check_plan(plan: dict[str, Any]) -> None:
    """Refuse a plan that could not support an honest comparison. Raises on the first violation."""
    require(plan, schema("plan"), "plan")
    if plan["protocol"] != PROTOCOL:
        raise EvalError("protocol_unknown", plan["protocol"])
    slots, budgets = plan["slots"], plan["budgets"]
    if len({slot["slot_id"] for slot in slots}) != len(slots):
        raise EvalError("slot_duplicate")
    counts = Counter(slot["family"] for slot in slots)
    if any(counts[family] != SLOTS_PER_FAMILY for family in FAMILIES):
        raise EvalError("stratum_incomplete", str(dict(counts)))
    seen: dict[tuple[str, str], str] = {}
    sources: set[str] = set()
    for slot in slots:
        where = slot["slot_id"]
        if slot["budget"] not in budgets:
            raise EvalError("budget_unknown", where)
        if (slot["status"] == "blocked") != (slot["blocker"] is not None):
            raise EvalError("blocker_mismatch", where)
        if slot["split"] == "protected":
            if any(slot[key] is not None for key in _DISCLOSING):
                raise EvalError("protected_slot_disclosed", where)
            if slot["status"] == "ready" and slot["custody_commitment"] is None:
                raise EvalError("custody_commitment_required", where)
            continue
        if slot["custody_commitment"] is not None:
            raise EvalError("development_slot_in_custody", where)
        missing = [
            key
            for key in (
                "title",
                "failure_family",
                "lineage",
                "reference",
                "language",
                "difficulty",
                "expects_abstention",
                "cutoff",
            )
            if slot[key] is None
        ]
        if missing:
            raise EvalError("slot_incomplete", f"{where}: {','.join(missing)}")
        if slot["source"] == "public_historical":
            if not slot["base_sha"] or not slot["fix_sha"] or slot["base_sha"] == slot["fix_sha"]:
                raise EvalError("historical_pin_required", where)
            if slot["status"] == "ready" and not slot["fail_to_pass"]:
                raise EvalError("historical_replay_required", where)
        instant(slot["cutoff"])
        if slot["reference"] in sources:
            raise EvalError("source_duplicate", where)
        sources.add(slot["reference"])
        # A family or lineage may repeat inside one split, never across splits.
        for kind in ("failure_family", "lineage"):
            if seen.setdefault((kind, slot[kind]), slot["split"]) != slot["split"]:
                raise EvalError("split_not_disjoint", f"{where}: {slot[kind]}")


def plan_digest(plan: dict[str, Any]) -> str:
    return digest(plan)


def coverage(plan: dict[str, Any]) -> dict[str, Any]:
    """What the public half covers, and what is still unknown about the protected half."""
    public = [slot for slot in plan["slots"] if slot["split"] == "development"]
    return {
        "slots": len(plan["slots"]),
        "development": len(public),
        "protected": len(plan["slots"]) - len(public),
        "ready": sum(slot["status"] == "ready" for slot in plan["slots"]),
        "blocked": dict(sorted(Counter(s["blocker"] for s in plan["slots"] if s["blocker"]).items())),
        "development_languages": dict(sorted(Counter(s["language"] for s in public).items())),
        "development_difficulty": dict(sorted(Counter(s["difficulty"] for s in public).items())),
        "development_abstentions": sum(bool(s["expects_abstention"]) for s in public),
        "development_sources": dict(sorted(Counter(s["source"] for s in public).items())),
    }


_WORD = re.compile(r"\w+")


def words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())
