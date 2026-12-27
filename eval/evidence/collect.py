"""Run every measurement at once and keep a short record. Usage: uv run python eval/evidence/collect.py OUT.json

Needs GEFI_MODEL_PRODUCT_REPO, node and rustc. Takes about a minute. Full reports are identified by digest only.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from gefi_model.evaluation.receipts import environment, revision, source_digest

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = (
    "plan",
    "tasks",
    "replay",
    "cash compare",
    "cash faults",
    "cash sweep",
    "cash product-tests",
    "quant control",
    "quant faults",
)


def run(command: str) -> dict[str, Any]:
    done = subprocess.run(  # noqa: S603 - fixed commands
        [sys.executable, "-c", "from gefi_model.cli import main; raise SystemExit(main())", "eval", *command.split()],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=600,
    )
    row: dict[str, Any] = {"command": f"uv run gefi-model eval {command}", "exit_code": done.returncode}
    if done.returncode not in (0, 1) or not done.stdout:
        return {**row, "state": "not_run", "error": done.stderr[-300:]}
    report = json.loads(done.stdout)
    facts = {k: v if isinstance(v, (str, int, bool)) else len(v) for k, v in report.items() if v is not None}
    return {**row, "output_sha256": hashlib.sha256(done.stdout.encode()).hexdigest(), "facts": facts}


def main(out: Path) -> int:
    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(run, COMMANDS))
    record = {
        "schema": "gefi.model.eval-evidence.v1",
        "code": revision(ROOT),
        "evaluator_source_digest": source_digest(ROOT / "src" / "gefi_model" / "evaluation"),
        "environment": environment(),
        "evidence_class": "synthetic_benchmark",
        "independent_human_acceptance": "absent",
        "results": rows,
    }
    out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return 0 if all(row["exit_code"] == 0 for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
