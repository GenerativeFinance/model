"""Ask which committed faults the product's own Python tests would miss. The checkout is copied, never changed.

Covers the five test files that target these calculations directly. A fault that they miss may still be caught by other
product checks, such as the TypeScript suite or the conformance scripts, which are not run here.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ..canonical import EvalError
from .runner import mutants

SERVICE = "platform/services/quant-engine"
TESTS = (
    "tests/test_cash.py",
    "tests/test_runway.py",
    "tests/test_working_capital.py",
    "tests/test_working_capital_boundaries.py",
    "tests/test_working_capital_overdue.py",
)


def run(product: Path, *, workers: int = 4) -> dict[str, Any]:
    def one(mutation: dict[str, Any] | None) -> int:
        with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
            for part in (SERVICE, "platform/packages/calc"):
                skip = shutil.ignore_patterns("__pycache__", "node_modules", ".venv")
                shutil.copytree(product / part, Path(scratch) / part, ignore=skip)
            root = Path(scratch) / SERVICE
            for edit in mutation["python"] if mutation else []:
                target = root / "gefi_quant" / edit["file"]
                text = target.read_text(encoding="utf-8")
                if text.count(edit["old"]) != 1:
                    raise EvalError("mutation_does_not_apply", edit["file"])
                target.write_text(text.replace(edit["old"], edit["new"]), encoding="utf-8")
            command = [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *TESTS]
            env = {"PATH": os.environ["PATH"], "HOME": scratch, "LANG": "C.UTF-8"}
            return subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=120).returncode  # noqa: S603

    faults = mutants()
    with ThreadPoolExecutor(workers) as pool:
        control, *codes = pool.map(one, [None, *faults])
    if control != 0:
        raise EvalError("control_not_clean", f"exit status {control}")
    if any(code not in (0, 1) for code in codes):
        raise EvalError("product_suite_broken")
    missed = [fault["id"] for fault, code in zip(faults, codes, strict=True) if code == 0]
    return {
        "schema": "gefi.model.product-suite-sensitivity.v1",
        "tests": list(TESTS),
        "faults": len(faults),
        "detected": len(faults) - len(missed),
        "missed": missed,
        "state": "failed" if missed else "passed",
        "limits": ["Python tests of five files only", "Faults chosen by this harness, not a random sample"],
    }
