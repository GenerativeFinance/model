"""Builders for benchmark outcomes. Every value is invented."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from gefi_model.canonical import digest
from gefi_model.evaluation import provenance, receipts
from gefi_model.evaluation.contamination import scan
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


# ---------------------------------------------------------------- a receipt with everything behind it

BEFORE, START, END, NOW, LATER = (f"2026-12-{day}T12:00:00Z" for day in (20, 21, 22, 23, 30))
KEY = b"key of a test, protects nothing!"
READY = deepcopy(PLAN)
for _slot in READY["slots"]:
    _slot.update(status="ready", blocker=None)


def cases_of(split: str) -> dict[str, dict[str, Any]]:
    """An invented question and answer for each slot. No protected task exists, and none is described here."""
    return {
        s["slot_id"]: {
            "prompt": f"Invented question about {s['slot_id']}",
            "answer": f"invented answer {i}",
            "cutoff": s["cutoff"] or "2026-12-24T00:00:00Z",
            "lineage": s["lineage"] or f"invented:{i}",
        }
        for i, s in enumerate(PLAN["slots"])
        if s["split"] == split
    }


CORPUS = [
    {
        "id": f"doc-{i}",
        "text": f"A public note about topic {i}",
        "available_at": "2020-01-01T00:00:00Z",
        "lineage": f"note:{i}",
    }
    for i in range(3)
]


def evidence(
    split: str = "protected", *, plan: dict[str, Any] = READY, **changes: Any
) -> tuple[dict[str, Any], provenance.Context]:
    """A receipt that verifies, and its context. `changes` go to `receipts.build`."""
    who = changes.pop("identity", identity(retrieval_digest=digest("index")))
    cases = cases_of(split)
    key = KEY if split == "protected" else None
    slots = [s for s in plan["slots"] if s["split"] == split]
    rows = changes.pop("outcomes", None) or [outcome(s) for s in slots]
    expected = {s["slot_id"]: bool(s["expects_abstention"]) for s in slots}
    seed = changes.pop("seed", 1)
    code = {"commit": None, "clean": False}
    registration = provenance.register(
        plan,
        who,
        subject_owner=OWNER,
        evaluator=EVALUATOR,
        split=split,
        seed=seed,
        cases=cases,
        corpus=CORPUS,
        registered_at=BEFORE,
        case_key=key,
        abstentions=expected if key else None,
        run_facts={"code": code, "environment": receipts.environment()} if key else None,
    )
    reports = [
        scan(
            {**s, **{k: cases[s["slot_id"]][k] for k in ("cutoff", "lineage")}},
            cases[s["slot_id"]]["prompt"],
            cases[s["slot_id"]]["answer"],
            CORPUS,
            subject_digest=digest(who),
        )
        for s in slots
    ]
    values: dict[str, Any] = {
        "identity": who,
        "evaluator": EVALUATOR,
        "subject_owner": OWNER,
        "split": split,
        "evidence_class": "synthetic_benchmark",
        "integration": "integrated",
        "commands": ["invented"],
        "contamination": reports,
        "evaluator_source": provenance.own_source(),
        "code": code,
        "started_at": START,
        "finished_at": END,
        "seed": seed,
        "abstentions": expected,
        "registration": registration,
    }
    receipt = receipts.build(plan, rows, **{**values, **changes})
    head = digest("last entry")
    book = {
        "head": head,
        "problems": [],
        "set": {
            "holdout": registration["case_set"],
            "state": "scored",
            "custodian": {"kind": "human", "id": "keeper"},
            "model": registration["subject_digest"],
            "plan": registration["plan_digest"],
            "generation": 1,
            "released_to": {"kind": "agent", "id": EVALUATOR},
            "run": receipt["receipt_digest"],
        },
    }
    context = provenance.Context(
        plan=plan,
        outcomes=rows,
        now=NOW,
        registration=registration,
        cases=cases,
        corpus=CORPUS,
        reports=reports,
        abstentions=expected,
        case_key=key,
        canaries=(),
        custody=book if split == "protected" else None,
        custody_head=head if split == "protected" else None,
        opened_before=(),
    )
    return receipt, context


def resealed(document: dict[str, Any], name: str = "digest", **changes: Any) -> dict[str, Any]:
    """The document with other content and a digest that fits it. Anybody can do this."""
    body = {k: v for k, v in {**document, **changes}.items() if k != name}
    return {**body, name: digest(body)}
