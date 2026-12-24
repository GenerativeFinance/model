"""Compare the three rankings on the synthetic regressions, with the same replay budget (#23).

From `tests/`: `python -m repo.compare_diagnosis [budget] [unrelated changed files]`. It uses the real pinned indexer
when GEFI_MODEL_PRODUCT_REPO is set and the test double otherwise; the output says which.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from repo.local_executor import LocalExecutor, factory
from repo.regressions import CASES, SEEN, Case, Lessons, build, noise
from repo.support import GEFI, ROOT
from repo.upstream_double import DoubleBridge

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.store import Store
from gefi_model.adapters.repo.upstream.bridge import Bridge
from gefi_model.diagnosis.contracts import Investigation, Symptom
from gefi_model.diagnosis.evaluate import Scored, summary
from gefi_model.diagnosis.investigate import investigate
from gefi_model.diagnosis.replay import PortReplayer
from gefi_model.diagnosis.suspects import Arm

ARMS: tuple[Arm, ...] = ("fingerprint", "graph", "graph_lessons")
ROOTS = ("platform/ci/tests", "platform/ci")


class Lab:
    """One case, indexed at both commits. Arms run on the same bytes."""

    def __init__(self, case: Case, folder: Path, bridge: Any) -> None:
        self.case = case
        repo, self.good, self.bad = build(case, folder / "repo")
        self.git, store = Git(repo.path), Store(folder / "index")
        for commit in (self.good, self.bad):
            store.build(self.git, bridge, commit, use_members=False)
        self.good_index, self.bad_index = (Index(self.git, store.open(c)[0]) for c in (self.good, self.bad))
        self.symptom = Symptom(
            test_id=f"test_steps.StepTests.{case.test}", test_path="platform/ci/tests/test_steps.py",
            check="python-ci-tests", message=case.message, seen_at=SEEN,
        )  # fmt: skip

    def run(self, arm: Arm = "graph_lessons", budget: int = 12, replay: bool = True) -> tuple[Investigation, int]:
        case, started = self.case, time.monotonic()
        good = "f" * 40 if case.base_missing else self.good
        executor = LocalExecutor(self.git, ROOTS, flip=case.flip)
        replayer = PortReplayer(executor, factory(self.bad), self.git, good, self.bad, self.symptom.test_id)
        try:
            result = investigate(
                self.git, good, self.bad, self.bad_index, self.symptom, good_index=self.good_index,
                replayer=replayer if replay else None, knowledge=Lessons(case.lessons) if case.lessons else None,
                past=case.past, budget=budget, arm=arm,
            )  # fmt: skip
        finally:
            executor.close()
        return result, int(1000 * (time.monotonic() - started))


def _case(job: tuple[Case, Path, Any, int]) -> dict[Arm, Scored]:
    case, folder, bridge, budget = job
    lab = Lab(case, folder, bridge)
    out = {}
    for arm in ARMS:
        result, wall = lab.run(arm, budget)
        out[arm] = Scored(case.name, case.family, case.cause, result, wall)
    return out


def main() -> None:
    budget, extra = (int(sys.argv[n]) if len(sys.argv) > n else fallback for n, fallback in ((1, 12), (2, 6)))
    cases = [replace(c, bad={**noise(extra), **c.bad}) for c in CASES]
    with tempfile.TemporaryDirectory() as name, ThreadPoolExecutor(4) as pool:
        lock = json.loads((ROOT / "contracts/gefi-lock.json").read_bytes())
        bridge: Any = Bridge(GEFI, lock, Path(name, "cache")) if GEFI else DoubleBridge()
        if GEFI:
            bridge.materialize()
        rows = list(pool.map(_case, [(c, Path(name, str(n)), bridge, budget) for n, c in enumerate(cases)]))
    document = {
        "suite": "synthetic regressions", "cases": len(cases), "budget": budget, "unrelated_changes_at_least": extra,
        "integration": "mock", "indexer": "pinned upstream" if GEFI else "test double",
        "adjudication_by_a_person": "not_run", "times": "four cases at once on shared cores",
        "arms": {arm: summary(r[arm] for r in rows) for arm in ARMS},
    }  # fmt: skip
    print(json.dumps(document, indent=1))


if __name__ == "__main__":
    main()
