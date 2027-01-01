"""Time stable repeated portfolio replays with only public synthetic cases."""

from __future__ import annotations

import argparse
import json
import time
from math import ceil
from pathlib import Path
from statistics import median

from gefi_model.evaluation import GEFI_PIN, portfolio


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", type=Path)
    parser.add_argument("--catalogue-commit", default=GEFI_PIN)
    parser.add_argument("--per-family", type=int, default=32, choices=range(4, 129), metavar="4..128")
    parser.add_argument("--rounds", type=int, default=5, choices=range(2, 21), metavar="2..20")
    args = parser.parse_args()
    timings, staged = [], set()
    for _ in range(args.rounds):
        start = time.perf_counter_ns()
        report = portfolio.run(args.per_family, product=args.product, catalogue_commit=args.catalogue_commit)
        timings.append(time.perf_counter_ns() - start)
        staged.add(report["assessment_digest"])
    if len(staged) != 1:
        raise RuntimeError("repeated evaluations changed the assessment digest")
    timings.sort()
    print(json.dumps({
        "integration": "mock", "calculation_subject": report["calculation_subject"], "cases": args.per_family * 8,
        "rounds": args.rounds, "p50_ms": round(median(timings) / 1e6, 3),
        "p95_ms": round(timings[ceil(0.95 * len(timings)) - 1] / 1e6, 3),
        "assessment_digest": staged.pop(), "residuals": len(report["residuals"]),
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
