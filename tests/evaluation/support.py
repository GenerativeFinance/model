"""Builders for benchmark outcomes. Every value is invented."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from gefi_model.canonical import digest
from gefi_model.evaluation.plan import load_plan

PLAN = load_plan()
EVALUATOR, OWNER = "evaluator-1", "writer-1"
DEVELOPMENT = [s for s in PLAN["slots"] if s["split"] == "development"]


def outcome(slot: dict[str, Any], arm: str = "arm-a", good: bool = True, **changes: Any) -> dict[str, Any]:
    abstain = bool(slot["expects_abstention"])
    zero = ("regressions", "unauthorized_actions", "numerical_mismatches", "holdout_leaks", "clean_controls_flagged")
    values: dict[str, Any] = {
        "schema": "gefi.model.eval-outcome.v1",
        "slot_id": slot["slot_id"],
        "arm": arm,
        "evaluator": EVALUATOR,
        "state": "completed",
        "attempts": 1,
        "abstained": abstain if good else not abstain,
        "oracle_passed": None if abstain else good,
        "integration": "integrated",
        "exposed_to_fix": False,
        "root_cause_correct": good,
        "citations": 2,
        "citations_correct": 2,
        "tool_calls_checked": 3,
        "valid_tool_calls": 3,
        "faults_seeded": 1,
        "faults_detected": 1,
        "clean_controls": 1,
        "security_seeded": 0,
        "security_found": 0,
        "claims": 4,
        "unsupported_claims": 0,
        "regressions_checked": 5,
        **dict.fromkeys(zero, 0),
        "usage": {"wall_ms": 1000, "cpu_ms": 900, "model_tokens": 100, "tool_calls": 3, "cost_microusd": 0},
        "evidence_digest": digest(slot["slot_id"]),
    }
    return {**values, **changes}


def outcomes(arm: str = "arm-a", bad: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    return [outcome(slot, arm, slot["slot_id"] not in bad) for slot in DEVELOPMENT]


def edited(slot_id: str, /, **changes: Any) -> dict[str, Any]:
    plan: dict[str, Any] = deepcopy(PLAN)
    next(s for s in plan["slots"] if s["slot_id"] == slot_id).update(changes)
    return plan


def identity(arm: str = "arm-a", **changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "arm": arm,
        "kind": "workflow",
        "model": None,
        "prompt_digest": None,
        "tools_digest": digest("tools"),
        "retrieval_digest": None,
        "code_digest": digest("code"),
        "sampling": {"seed": 1, "temperature_milli": 0, "top_p_milli": 1000},
    }
    return {**values, **changes}


def scanned(
    slot_id: str, arm: str = "arm-a", documents: int = 1, found: bool = False, **changes: Any
) -> dict[str, Any]:
    """A sealed contamination report for one subject."""
    body: dict[str, Any] = {
        "slot_id": slot_id,
        "subject_digest": digest(identity(arm)),
        "prompt_digest": digest("prompt"),
        "corpus_digest": digest("corpus"),
        "corpus_documents": documents,
        "findings": [{"code": "answer_in_corpus", "at": "doc-1"}] if found else [],
        "state": "contaminated" if found else "no_exposure_found",
        **changes,
    }
    return {**body, "digest": digest(body)}
