"""Run the denial table and the CI24 matrix and print one receipt.

    PYTHONPATH=tests uv run python -m isolation.evidence

`policy_validation` means decisions made by this code on synthetic input. It says nothing about containment.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from isolation.world import load, run_case

from gefi_model.canonical import digest
from gefi_model.policy.common import REASONS

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "policy" / "ci24-matrix.v1.json"


def _run_tests(*nodes: str) -> str:
    """`passed` only if every named test ran and passed. A test that this host skips is `unavailable`."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *nodes]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False, timeout=300)
    if done.returncode == 0 and " skipped" in done.stdout:
        return "unavailable"
    return "passed" if done.returncode == 0 and f"{len(nodes)} passed" in done.stdout else "failed"


def report() -> dict[str, Any]:
    results = {case["id"]: (case, run_case(case)) for case in load()}
    failed = [name for name, (case, outcome) in results.items() if not outcome.ok(case)]
    observed = {name: outcome.label for name, (_, outcome) in results.items()}
    controls = []
    for item in json.loads(MATRIX.read_text("utf-8"))["controls"]:
        good, bad = item["local_positive"], item["local_negative"]
        entry = {"control": item["control"]}
        if "::" in good:
            entry |= {"state": _run_tests(good, bad), "tests": f"{good} {bad}"}
        else:
            matched = observed[good] == "allowed" and observed[bad] == item["expected_reason"]
            entry |= {"state": "passed" if matched and not {good, bad} & set(failed) else "failed"}
        controls.append(entry)
    body = {
        "contract": "gefi.model.policy-evidence.v1",
        "evidence_class": "policy_validation",
        "data": "synthetic",
        "cases": len(observed),
        "failed": failed,
        "denial_reasons_observed": sorted(set(observed.values()) & set(REASONS)),
        "ci24": controls,
        "ci24_all_local_pairs_passed": all(item["state"] == "passed" for item in controls),
        "ci24_qualified": False,  # Needs an accepted upstream standard and an independent reviewer, not a script.
        "observations_digest": digest(observed),
        "independent_review": "pending",
    }
    return {**body, "digest": digest(body)}


if __name__ == "__main__":
    result = report()
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    raise SystemExit(1 if result["failed"] or any(c["state"] == "failed" for c in result["ci24"]) else 0)
