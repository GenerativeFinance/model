"""Reproducible evaluation receipts.

A receipt binds every identity that can change a result. `verify` recomputes the arithmetic from the retained outcomes
and nothing else. Where the numbers came from is checked in provenance.py, and only that opens the way to an assessment.
A receipt is not a signature and does not authenticate its evaluator.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import PROTOCOL
from .canonical import EvalError, digest, identical, sha256_hex
from .contamination import check_report
from .plan import instant, plan_digest, schema
from .schema import require
from .scoring import RULE, score

SCHEMA = "gefi.model.eval-receipt.v2"
LEGACY = "gefi.model.eval-receipt.v1"  # names no registration, so nobody can tell what was planned
_FLOATING = {"latest", "main", "master", "head", "default"}


def environment() -> dict[str, str]:
    """Only facts that affect a replay. No host name, user or path."""
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "system": platform.system(),
        "machine": platform.machine(),
    }


def source_digest(root: Path, pattern: str = "*.py") -> str:
    """Digest of the evaluator's own source, so a changed scorer gives a different receipt."""
    files = sorted(p for p in root.rglob(pattern) if "__pycache__" not in p.parts)
    return digest({p.relative_to(root).as_posix(): sha256_hex(p.read_bytes()) for p in files})


def revision(repo: Path) -> dict[str, Any]:
    git = shutil.which("git")
    if git is None:
        return {"commit": None, "clean": False}
    head, dirty = (
        subprocess.run([git, "-C", str(repo), *args], capture_output=True, text=True)  # noqa: S603
        for args in (("rev-parse", "HEAD"), ("status", "--porcelain"))
    )
    return {
        "commit": head.stdout.strip() if head.returncode == 0 and head.stdout.strip() != "HEAD" else None,
        "clean": head.returncode == 0 and not dirty.stdout.strip(),
    }


def check_identity(identity: dict[str, Any]) -> str:
    """A subject is one exact configuration. Any changed field is a different subject."""
    require(identity, schema("subject"), "subject")
    model = identity["model"]
    if model is not None and model["revision"].casefold() in _FLOATING:
        raise EvalError("model_revision_not_pinned", model["revision"])
    return digest(identity)


def _mocked(outcomes: list[dict[str, Any]]) -> list[str]:
    return sorted(o["slot_id"] for o in outcomes if o["integration"] != "integrated")


def _exposed(outcomes: list[dict[str, Any]]) -> list[str]:
    return sorted(o["slot_id"] for o in outcomes if o["exposed_to_fix"])


def exposure(identity: dict[str, Any], outcomes: list[dict[str, Any]], reports: list[dict[str, Any]]) -> dict[str, Any]:
    """What the scan reports and the outcomes say together about earlier exposure."""
    # An arm that retrieves documents was not checked by a scan of none.
    empty = identity["retrieval_digest"] is not None
    scanned = {report["slot_id"] for report in reports if report["corpus_documents"] or not empty}
    return {
        "digests": sorted(r["digest"] for r in reports),
        "exposed": sorted({r["slot_id"] for r in reports if r["findings"]} | set(_exposed(outcomes))),
        "not_scanned": sorted(o["slot_id"] for o in outcomes if o["slot_id"] not in scanned),
    }


def build(
    plan: dict[str, Any],
    outcomes: list[dict[str, Any]],
    *,
    identity: dict[str, Any],
    evaluator: str,
    subject_owner: str,
    split: str,
    evidence_class: str,
    integration: str,
    commands: list[str],
    contamination: list[dict[str, Any]],
    evaluator_source: str,
    code: dict[str, Any],
    started_at: str,
    finished_at: str,
    seed: int,
    abstentions: dict[str, bool] | None = None,
    registration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`registration` is what was fixed before the run, from `provenance.register`.

    `abstentions` is the custodian's expectation for each protected slot. The receipt does not store it, but the reasons
    in its score can reveal it: a receipt for the protected split stays with the custodian.
    """
    if instant(finished_at) < instant(started_at):
        raise EvalError("receipt_time_order")
    if evidence_class not in ("synthetic_benchmark", "reproduced", "demo"):
        # Nothing this harness runs is a production measurement.
        raise EvalError("evidence_class_not_supported", evidence_class)
    if integration not in ("mock", "integrated"):
        raise EvalError("integration_unknown", integration)
    if integration == "mock" and evidence_class == "reproduced":
        raise EvalError("mock_cannot_reproduce")
    subject = check_identity(identity)
    known = {slot["slot_id"] for slot in plan["slots"]}
    if any(report["slot_id"] not in known for report in contamination):
        raise EvalError("slot_unknown", "contamination report")
    if len({report["slot_id"] for report in contamination}) != len(contamination):
        raise EvalError("contamination_duplicate")
    for report in contamination:
        check_report(report, subject)
    result = score(
        plan,
        outcomes,
        arm=identity["arm"],
        evaluator=evaluator,
        subject_owner=subject_owner,
        split=split,
        abstentions=abstentions,
    )
    if integration == "integrated" and _mocked(outcomes):
        raise EvalError("outcome_is_mock", _mocked(outcomes)[0])
    body = {
        "schema": SCHEMA,
        "protocol": PROTOCOL,
        "registration": registration["digest"] if registration else None,
        "scoring_rule": RULE,
        "plan_digest": plan_digest(plan),
        "subject": identity,
        "subject_digest": subject,
        "subject_owner": subject_owner,
        "evaluator": evaluator,
        "evaluator_source_digest": evaluator_source,
        "code": code,
        "environment": environment(),
        "seed": seed,
        "split": split,
        "evidence_class": evidence_class,
        "integration": integration,
        "commands": commands,
        "outcomes_digest": digest(sorted(outcomes, key=lambda o: o["slot_id"])),
        "contamination": exposure(identity, outcomes, contamination),
        "score": result,
        "started_at": started_at,
        "finished_at": finished_at,
        "independent_human_acceptance": "absent",
    }
    return {**body, "receipt_digest": digest(body)}


def binding_findings(
    receipt: dict[str, Any],
    plan: dict[str, Any],
    outcomes: list[dict[str, Any]],
) -> list[str]:
    """Check receipt identity and outcome bindings without interpreting protected labels."""
    problems = [] if receipt.get("schema") in (SCHEMA, LEGACY) else ["receipt_schema_unknown"]
    body = {k: v for k, v in receipt.items() if k != "receipt_digest"}
    if digest(body) != receipt.get("receipt_digest"):
        problems.append("receipt_digest_mismatch")
    if receipt.get("plan_digest") != plan_digest(plan):
        problems.append("plan_digest_mismatch")
    if receipt.get("subject_digest") != digest(receipt.get("subject")):
        problems.append("subject_digest_mismatch")
    if receipt.get("outcomes_digest") != digest(sorted(outcomes, key=lambda o: o["slot_id"])):
        problems.append("outcomes_digest_mismatch")
    if receipt.get("independent_human_acceptance") != "absent":
        problems.append("receipt_claims_human_acceptance")
    if problems:
        return problems
    if receipt.get("protocol") != PROTOCOL:
        problems.append("receipt_protocol_mismatch")
    if receipt["split"] not in ("development", "protected"):
        problems.append("receipt_split_unknown")
    if receipt["integration"] not in ("mock", "integrated"):
        problems.append("integration_unknown")
    if receipt["integration"] == "mock" and receipt["evidence_class"] == "reproduced":
        problems.append("mock_cannot_reproduce")
    if receipt["evidence_class"] not in ("synthetic_benchmark", "reproduced", "demo"):
        problems.append("evidence_class_not_supported")
    if receipt["integration"] == "integrated" and any(o.get("integration") != "integrated" for o in outcomes):
        problems.append("outcome_is_mock")
    exposed = {o["slot_id"] for o in outcomes if o.get("exposed_to_fix") is not False}
    if exposed - set(receipt["contamination"]["exposed"]):
        problems.append("exposure_not_reported")
    return problems


def verify(
    receipt: dict[str, Any],
    plan: dict[str, Any],
    outcomes: list[dict[str, Any]],
    abstentions: dict[str, bool] | None = None,
) -> list[str]:
    """Recompute the arithmetic. An empty list means that the score follows from these outcomes, and no more."""
    if problems := binding_findings(receipt, plan, outcomes):
        return problems
    try:
        again = score(
            plan,
            outcomes,
            arm=receipt["subject"]["arm"],
            evaluator=receipt["evaluator"],
            subject_owner=receipt["subject_owner"],
            split=receipt["split"],
            abstentions=abstentions,
        )
    except EvalError as error:
        return [f"score_not_reproducible:{error.code}"]
    return [] if identical(again, receipt["score"]) else ["score_mismatch"]


def to_qualification_receipt(receipt: dict[str, Any], *, valid_until: str) -> dict[str, Any]:
    """Export in the shape of gefi.model.qualification-receipt.v1 (issue #2). The outcome is never `qualified`:
    only a verified human decision can produce that, and this function has none."""
    marks, seen = receipt["score"], receipt["contamination"]
    blockers = [("independent_human_acceptance_absent", "No authenticated human decision is bound to this receipt.")]
    if seen["exposed"]:
        blockers.append(("benchmark_exposed", "The subject could have seen the answer to at least one task."))
    if seen["not_scanned"]:
        blockers.append(("exposure_not_checked", "At least one task was not checked for earlier exposure."))
    metrics = [
        {"name": name, "numerator": marks[name]["numerator"], "denominator": marks[name]["denominator"]}
        for name in (
            "accepted_repairs",
            "root_cause_accuracy",
            "citation_accuracy",
            "tool_correctness",
            "test_fault_detection",
            "security_recall",
            "regressions",
            "unsupported_claims",
        )
    ]
    return {
        "contract": "gefi.model.qualification-receipt.v1",
        "receipt_id": f"eval-{receipt['receipt_digest'][:24]}",
        "subject": {
            "kind": receipt["subject"]["kind"],
            "id": receipt["subject"]["arm"],
            "digest": receipt["subject_digest"],
        },
        "owner": {"kind": "agent", "id": receipt["subject_owner"]},
        "evaluator": {"kind": "agent", "id": receipt["evaluator"]},
        "suite_id": receipt["protocol"],
        "suite_digest": receipt["plan_digest"],
        "outcome": "inconclusive",
        "metrics": metrics,
        "blockers": [{"code": code, "retryable": False, "message": message} for code, message in blockers],
        "limits": [
            f"split={receipt['split']}",
            "Synthetic or public development material is not production validation.",
        ],
        "evidence": [],
        "evidence_class": receipt["evidence_class"],
        "integration": receipt["integration"],
        "valid_from": receipt["finished_at"],
        "valid_until": valid_until,
    }
