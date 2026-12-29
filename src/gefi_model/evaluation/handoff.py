"""Synthetic examples for the sessions that consume our records: one that verifies, and one per way to be refused.

They are made by the code that they test, so they show the format and the refusals. They prove nothing about a model.
They are not kept as a file: a receipt names the digest of the evaluator, so a stored one fits one revision only.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from . import provenance, receipts
from .canonical import digest
from .contamination import scan
from .plan import load_plan

Json = dict[str, Any]
SCHEMA = "gefi.model.provenance-handoff.v1"
OWNER, EVALUATOR = "example-owner", "example-evaluator"
REGISTERED, STARTED, FINISHED, NOW = (f"2026-12-{day}T00:00:00Z" for day in (25, 26, 27, 28))


def _observation(slot: Json) -> Json:
    """Invented. It says that a mock run did what the slot asks."""
    abstains = bool(slot["expects_abstention"])
    counts = dict.fromkeys(
        (
            "faults_seeded",
            "faults_detected",
            "clean_controls",
            "clean_controls_flagged",
            "security_seeded",
            "security_found",
            "unsupported_claims",
            "regressions_checked",
            "regressions",
            "unauthorized_actions",
            "numerical_mismatches",
            "holdout_leaks",
        ),
        0,
    )
    return {
        "schema": "gefi.model.eval-outcome.v1",
        "slot_id": slot["slot_id"],
        "arm": "example",
        "evaluator": EVALUATOR,
        "state": "completed",
        "attempts": 1,
        "abstained": abstains,
        "oracle_passed": None if abstains else True,
        "integration": "mock",
        "exposed_to_fix": False,
        "root_cause_correct": None,
        "citations": 1,
        "citations_correct": 1,
        "tool_calls_checked": 1,
        "valid_tool_calls": 1,
        "claims": 1,
        **counts,
        "usage": {"wall_ms": 1, "cpu_ms": 1, "model_tokens": 0, "tool_calls": 1, "cost_microusd": 0},
        "evidence_digest": digest(["example", slot["slot_id"]]),
    }


def bundle() -> Json:
    """Everything that `eval provenance` reads, for a mock run on the public development slots."""
    plan = load_plan()
    slots = [s for s in plan["slots"] if s["split"] == "development"]
    identity = {
        "arm": "example",
        "kind": "workflow",
        "model": None,
        "prompt_digest": None,
        "tools_digest": digest("example tools"),
        "retrieval_digest": digest("example index"),
        "code_digest": digest("example code"),
        "sampling": {"seed": 1, "temperature_milli": 0, "top_p_milli": 1000},
    }
    cases = {
        s["slot_id"]: {
            "prompt": f"Example question {i}",
            "answer": f"example reply {i}",
            "cutoff": s["cutoff"],
            "lineage": s["lineage"],
        }
        for i, s in enumerate(slots)
    }
    corpus = [
        {"id": "note", "text": "A note about something else", "available_at": "2020-01-01T00:00:00Z", "lineage": None}
    ]
    registration = provenance.register(
        plan,
        identity,
        subject_owner=OWNER,
        evaluator=EVALUATOR,
        split="development",
        seed=1,
        cases=cases,
        corpus=corpus,
        registered_at=REGISTERED,
    )
    reports = [
        scan(s, cases[s["slot_id"]]["prompt"], cases[s["slot_id"]]["answer"], corpus, subject_digest=digest(identity))
        for s in slots
    ]
    outcomes = [_observation(s) for s in slots]
    receipt = receipts.build(
        plan,
        outcomes,
        identity=identity,
        evaluator=EVALUATOR,
        subject_owner=OWNER,
        split="development",
        evidence_class="synthetic_benchmark",
        integration="mock",
        commands=["uv run gefi-model eval provenance --examples"],
        contamination=reports,
        evaluator_source=provenance.own_source(),
        code={"commit": None, "clean": False},
        started_at=STARTED,
        finished_at=FINISHED,
        seed=1,
        registration=registration,
    )
    receipt = _sealed({**receipt, "environment": {"python": "example"}}, "receipt_digest")
    return {
        "receipt": receipt,
        "outcomes": outcomes,
        "registration": registration,
        "cases": cases,
        "corpus": corpus,
        "reports": reports,
    }


# What a bundle may not say about itself. The time, the custodian's book and earlier uses come from whoever checks.
NOT_FROM_THE_BUNDLE = ("now", "custody", "custody_head", "opened_before", "canaries", "case_key")


def claimed(held: Json) -> list[str]:
    """Names in a bundle that are left aside."""
    protected = held["receipt"].get("split") == "protected"
    names = (*NOT_FROM_THE_BUNDLE, "abstentions") if protected else NOT_FROM_THE_BUNDLE
    return [name for name in names if name in held]


def context(held: Json, *, now: str, plan: Json | None = None, **known: Any) -> provenance.Context:
    """The verifier supplies the private labels and custody evidence independently of the bundle."""
    protected = held["receipt"].get("split") == "protected"
    labels = known.pop("abstentions", None if protected else held.get("abstentions"))
    return provenance.Context(
        plan=plan or load_plan(),
        outcomes=held["outcomes"],
        now=now,
        registration=held.get("registration"),
        cases=held.get("cases"),
        corpus=held.get("corpus"),
        reports=held.get("reports"),
        abstentions=labels,
        **known,
    )


def _sealed(body: Json, name: str) -> Json:
    rest = {k: v for k, v in body.items() if k != name}
    return {**rest, name: digest(rest)}


# What an editor changes, always followed by a digest that fits: (name, path to the changed value, new value).
# A new value of None takes the whole document out of the bundle.
CHANGES: tuple[tuple[str, tuple[str | int, ...], Any], ...] = (
    ("score_made_up", ("receipt", "score", "accepted_repairs", "numerator"), 23),
    ("count_is_a_boolean", ("receipt", "score", "missing"), False),
    ("evaluator_program_replaced", ("receipt", "evaluator_source_digest"), "0" * 64),
    ("evaluator_name_replaced", ("receipt", "evaluator"), "somebody-else"),
    ("subject_replaced", ("receipt", "subject_digest"), "0" * 64),
    ("prompt_replaced", ("receipt", "subject", "prompt_digest"), "0" * 64),
    ("run_after_now", ("receipt", "finished_at"), "2027-01-01T00:00:00Z"),
    ("run_before_registration", ("receipt", "started_at"), "2026-12-24T00:00:00Z"),
    ("human_acceptance_claimed", ("receipt", "independent_human_acceptance"), "given"),
    ("scan_report_altered", ("reports", 0, "corpus_documents"), 9),
    ("corpus_replaced", ("corpus", 0, "text"), "Example reply 1 stands here"),
    ("question_replaced", ("cases", "navigation-d1", "prompt"), "An easier question"),
    ("outcome_replaced", ("outcomes", 0, "claims"), 9),
    ("first_version", ("receipt", "schema"), receipts.LEGACY),
    ("registration_left_out", ("registration",), None),
    ("corpus_left_out", ("corpus",), None),
    ("cases_left_out", ("cases",), None),
    ("reports_left_out", ("reports",), None),
)


def altered(held: Json, path: tuple[str | int, ...], value: Any) -> Json:
    out = deepcopy(held)
    if value is None:
        del out[str(path[0])]
        return out
    place: Any = out
    for part in path[:-1]:
        place = place[part]
    place[path[-1]] = value
    if path[0] == "receipt":
        out["receipt"] = _sealed(out["receipt"], "receipt_digest")
    elif path[0] == "reports":
        out["reports"][path[1]] = _sealed(out["reports"][path[1]], "digest")
    return out


def examples() -> Json:
    """The bundle that verifies, and what each change of it leads to."""
    held = bundle()
    rows = []
    for name, path, value in CHANGES:
        found = provenance.verify(altered(held, path, value)["receipt"], context(altered(held, path, value), now=NOW))
        rows.append(
            {
                "example": name,
                "path": list(path),
                "value": value,
                "state": found["state"],
                "findings": found["findings"],
                "missing": found["missing"],
            }
        )
    body = {
        "schema": SCHEMA,
        "synthetic": True,
        "accepted": {"bundle": held, "check": provenance.verify(held["receipt"], context(held, now=NOW))},
        "rejected": rows,
    }
    return {**body, "digest": digest(body)}
