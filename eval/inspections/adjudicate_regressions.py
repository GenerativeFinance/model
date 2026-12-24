"""Work out the cause of each of session 2's synthetic regressions by experiment, and compare it with the label.

Usage: PYTHONPATH=CHECKOUT/src:CHECKOUT/tests python eval/inspections/adjudicate_regressions.py

Nothing of session 2 is used except the case data. For each changed file the named test runs twice: with only that
file changed in the good version, and with only that file restored in the failing version. The labels are hidden from
the experiment and compared at the end.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

Tree = dict[str, Any]


def passes(tree: Tree, test: str) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as scratch:
        for path, content in tree.items():
            place = Path(scratch) / path
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_bytes(content if isinstance(content, bytes) else content.encode())
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-B", "-m", "unittest", f"tests.test_steps.StepTests.{test}"],
            cwd=Path(scratch) / "platform/ci",
            env={"PYTHONPATH": "."},
            capture_output=True,
            text=True,
            timeout=30,
        )
    return done.returncode == 0, done.stderr


def change(tree: Tree, edits: Tree) -> Tree:
    return {path: text for path, text in {**tree, **edits}.items() if text is not None}


def study(case: Any) -> dict[str, Any]:
    good, bad = change(case.good, {}), change(case.good, case.bad)
    changed = [p for p in case.bad if case.good.get(p) != case.bad[p] and "/extra_" not in p]
    good_passes, bad_passes = passes(good, case.test)[0], passes(bad, case.test)
    alone = [p for p in changed if not passes(change(good, {p: case.bad[p]}), case.test)[0]]
    cures = [p for p in changed if passes(change(bad, {p: case.good.get(p)}), case.test)[0]]
    label = sorted(case.cause)
    if not good_passes or bad_passes[0] or case.base_missing:
        agrees = not label  # The versions do not show a regression, or the good one cannot be seen.
    else:
        without = passes(change(bad, {p: case.good.get(p) for p in label}), case.test)[0]
        agrees = bool(label) and without and set(cures) <= set(label)
    return {
        "case": case.name,
        "label": [p.removeprefix("platform/ci/") for p in label],
        "good_passes": good_passes,
        "bad_passes": bad_passes[0],
        "message_found": bad_passes[0] or case.message in bad_passes[1],
        "breaks_alone": [p.removeprefix("platform/ci/") for p in alone],
        "restoring_it_cures": [p.removeprefix("platform/ci/") for p in cures],
        "label_agrees": agrees,
    }


def main() -> int:
    cases = importlib.import_module("repo.regressions").CASES
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(study, cases))
    good = all(row["label_agrees"] for row in rows)
    for row in rows:
        sys.stdout.write(json.dumps(row) + "\n")
    sys.stdout.write(json.dumps({"cases": len(rows), "labels_agree": sum(r["label_agrees"] for r in rows)}) + "\n")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
