"""Run the institutional control assessment on private, disposable synthetic state."""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from statistics import median
from typing import Any

from gefi_model.canonical import digest
from gefi_model.ops.authority_drill import run_authority_drill
from gefi_model.ops.contracts import Usage
from gefi_model.ops.drill import REPO, Site, about, run_drill
from gefi_model.ops.incident import triage

ROOT = Path(__file__).resolve().parents[2]
CASES = (
    "tests/isolation/test_institutional_readiness.py",
    "tests/isolation/test_research_isolation.py",
    "tests/isolation/test_authority_drill.py",
    "tests/isolation/test_archive.py::test_damage",
    "tests/isolation/test_broker.py::test_a_new_digest_after_an_edit_does_not_carry_the_approval_over",
    "tests/isolation/test_independence.py::test_a_verdict_counts_only_for_its_own_run",
    "tests/isolation/test_independence.py::test_a_run_that_is_cancelled_on_the_base_never_starts_the_candidate",
    "tests/isolation/test_ops.py::test_a_damaged_backup_restores_nothing",
    "tests/isolation/test_ops.py::test_a_killed_restore_leaves_nothing_and_can_be_repeated",
    "tests/integration/test_assisted_review.py::test_a_model_cannot_be_its_own_independent_challenger",
    "tests/integration/test_capability_qualification.py",
)
OPEN_CONTROLS = {
    "operator_identity_and_key_custody": "security_operations",
    "independent_checkpoint_retention": "security_operations",
    "real_guest_containment_and_worker_stop": "runtime_owner",
    "source_rights_and_financial_operation_integration": "research_and_product_owners",
    "custody_and_independent_capability_review": "independent_reviewer",
    "backup_media_and_host_loss_recovery": "operations_owner",
    "incident_notification_and_escalation_delivery": "operations_owner",
}


def _git(*args: str) -> str:
    return subprocess.check_output(("git", *args), cwd=ROOT, text=True).strip()


def exercises(folder: Path) -> dict[str, Any]:
    """Use explicit case identities and publish statuses without failure text or fixture payloads."""
    xml = folder / "cases.xml"
    completed = subprocess.run(
        (sys.executable, "-m", "pytest", "-q", "-o", "junit_family=xunit1", "--junitxml", str(xml),
         "--basetemp", str(folder / "cases"), *CASES),
        cwd=ROOT, capture_output=True, check=False,
    )  # fmt: skip
    cases = []
    if xml.exists():
        # Pytest produced this report in a private local directory from the built-in synthetic cases.
        for case in ET.parse(xml).iterfind(".//testcase"):  # noqa: S314
            status = next((name for name in ("failure", "error", "skipped") if case.find(name) is not None), "passed")
            cases.append({"case": f"{case.attrib['classname']}::{case.attrib['name']}", "status": status})
    return {"suite_exit": completed.returncode, "cases": cases, "evidence_sha256": digest(cases) if cases else None}


def _timed(call: Callable[[], object], count: int) -> dict[str, float | int]:
    samples = []
    for _ in range(count):
        start = time.perf_counter_ns()
        call()
        samples.append(time.perf_counter_ns() - start)
    samples.sort()
    return {"samples": count, "p50_ms": round(median(samples) / 1e6, 3),
            "p95_ms": round(samples[math.ceil(0.95 * count) - 1] / 1e6, 3)}  # fmt: skip


def overhead(folder: Path, grants: int, count: int) -> dict[str, Any]:
    site = Site(folder)
    ops = site.operations(None)
    epoch = site.release(ops)
    for number in range(grants):
        envelope, _ = site.authority.grant(f"grant-{number}", epoch, site.now)
        ops.ledger.register_grant(envelope)
    anchor = ops.audit_checkpoint()
    ops = site.operations(ops.noted_trust_head, noted_audit_head=anchor.head, noted_audit_time=anchor.last_time)
    assert triage(ops.health()).level == "normal"

    def gate() -> None:
        with ops.ledger.admitting_run(epoch) as observed:
            assert observed == site.now

    attempts = 0

    def reserve() -> int:
        nonlocal attempts
        attempts += 1
        name = f"attempt-{attempts}"
        return ops.start_run(repo=REPO, task_id=name, run_id=name, **about(name))

    measured = {"authority_checkpoint": _timed(ops.audit_checkpoint, count),
                "admission_fence": _timed(gate, count), "full_reservation": _timed(reserve, count)}  # fmt: skip
    for name in ops.events.open_runs():
        ops.events.finish(name, "cancelled", Usage())
    ops.emergency_halt()
    incident = triage(ops.health())
    assert incident.level == "operator"
    return {"registered_grants": grants, "measurements": measured, "halt_escalation": list(incident.actions)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True, help="existing private folder outside any checkout")
    parser.add_argument("--samples", type=int, default=20, choices=range(5, 101), metavar="5..100")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="gefi-review-", dir=args.scratch) as temporary:
        folder = Path(temporary)
        work = exercises(folder)
        authority = run_authority_drill(folder / "authority")
        recovery = run_drill(folder / "recovery")
        controls = {"authority": authority["steps"], "recovery": recovery["steps"]}
        counts = {name: {"passed": sum(s["ok"] for s in rows), "total": len(rows)} for name, rows in controls.items()}
        result = {
            "integration": "mock", "model_revision": _git("rev-parse", "HEAD"),
            "tracked_edits": bool(_git("status", "--short", "--untracked-files=no")),
            "regressions": work, "drills": counts, "recovery_measurement": recovery["measured"],
            "overhead": [overhead(folder / f"load-{n}", n, args.samples) for n in (0, 100, 1000)],
            "unresolved_controls": OPEN_CONTROLS, "authorizes": False,
        }  # fmt: skip
    print(json.dumps(result, indent=2, sort_keys=True))
    if work["suite_exit"] or not work["cases"] or not authority["ok"] or not recovery["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
