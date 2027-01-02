"""Measure full provenance replay and paired scoring on invented development cases.

Run with PYTHONPATH=tests python -m evaluation.benchmark_integrity MODE 1000 10000.
Each size uses a separate process. No model, private task or actual cost is involved.
"""

from __future__ import annotations

import json
import resource
import subprocess
import sys
import time
from collections import Counter
from typing import Any

from evaluation.support import BEFORE, END, EVALUATOR, NOW, OWNER, PLAN, START, identity, outcome

from gefi_model.evaluation import arms, arms_examples, provenance, receipts
from gefi_model.evaluation.canonical import digest
from gefi_model.evaluation.contamination import Corpus, scan

Json = dict[str, Any]


def evaluation(size: int) -> tuple[Json, provenance.Context]:
    example = next(slot for slot in PLAN["slots"] if slot["split"] == "development")
    slots = [
        {**example, "slot_id": f"bench-{i}", "lineage": f"synthetic-lineage-{i}", "expects_abstention": False}
        for i in range(size)
    ]
    plan = {**PLAN, "slots": slots}
    who = identity(retrieval_digest=digest("benchmark index"))
    cases = {
        slot["slot_id"]: {
            "prompt": f"Invented question {i}",
            "answer": f"Example output number {i}",
            "lineage": slot["lineage"],
            "cutoff": slot["cutoff"],
        }
        for i, slot in enumerate(slots)
    }
    documents = [
        {
            "id": f"bench-document-{i}",
            "available_at": "2020-01-01T00:00:00Z",
            "lineage": None,
            "text": " ".join(f"doc{i}_word{j}" for j in range(50)),
        }
        for i in range(100)
    ]
    held = Corpus(documents)
    subject = digest(who)
    results = [
        {**outcome(slot), "integration": "mock", "oracle_passed": i % 10 != 0}
        for i, slot in enumerate(slots)
        if i % 20 != 1
    ]
    reports = [
        scan(s, cases[s["slot_id"]]["prompt"], cases[s["slot_id"]]["answer"], held, subject_digest=subject)
        for s in slots
    ]
    registered = provenance.register(
        plan,
        who,
        subject_owner=OWNER,
        evaluator=EVALUATOR,
        split="development",
        seed=1,
        cases=cases,
        corpus=documents,
        registered_at=BEFORE,
    )
    receipt = receipts.build(
        plan,
        results,
        identity=who,
        evaluator=EVALUATOR,
        subject_owner=OWNER,
        split="development",
        evidence_class="synthetic_benchmark",
        integration="mock",
        commands=["synthetic"],
        contamination=reports,
        evaluator_source=provenance.own_source(),
        code={"commit": None, "clean": False},
        started_at=START,
        finished_at=END,
        seed=1,
        registration=registered,
    )
    return receipt, provenance.Context(
        plan=plan,
        outcomes=results,
        now=NOW,
        registration=registered,
        cases=cases,
        corpus=documents,
        reports=reports,
    )


def measure(mode: str, size: int) -> Json:
    if mode == "provenance":
        receipt, context = evaluation(size)
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        started = time.perf_counter()
        checked = provenance.verify(receipt, context)
        elapsed = time.perf_counter() - started
        score = receipt["score"]
        assert checked["state"] == "verified", checked
        result: Json = {
            "scans": checked["scans_repeated"],
            "documents": len(context.corpus or ()),
            "score_digest": digest(score),
            "acceptance": score["accepted_repairs"],
            "failures": dict(Counter(reason for row in score["verdicts"] for reason in row["reasons"])),
            "simulated_cost": score["usage_per_accepted"]["cost_microusd"],
        }
    elif mode in ("arms", "diagnostics"):
        cases, origins, world, whole = arms_examples.material(variants=size // 100, families=100)
        plan = arms_examples.protocol(cases, origins)
        rows = arms_examples.observe(cases, whole)
        if mode == "diagnostics":
            for index, row in enumerate(arms_examples.of(rows, "tools_specialist")):
                # The invented confidence estimates exercise calibration, including its missing denominator.
                if index % 5:
                    row["confidence_bps"] = 7500
                if index % 10 == 1:
                    quote = next(claim for claim in row["explanation"]["claims"] if claim["kind"] == "citation")
                    quote["quote"] = "An unrelated sentence."
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        started = time.perf_counter()
        compared = arms.compare(plan, cases, rows, world)
        elapsed = time.perf_counter() - started
        result = {key: compared[key] for key in ("arms", "pairs", "readings")}
    else:
        raise ValueError(mode)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "integration": "mock",
        "mode": mode,
        "cases": size,
        "seconds": round(elapsed, 4),
        "extra_peak_mib": round((peak - before) / 1024, 2),
        **result,
    }


if __name__ == "__main__":
    if sys.argv[1] == "--one":
        sys.stdout.write(json.dumps(measure(sys.argv[2], int(sys.argv[3]))) + "\n")
    else:
        for size in sys.argv[2:]:
            subprocess.run([sys.executable, __file__, "--one", sys.argv[1], size], check=True)
