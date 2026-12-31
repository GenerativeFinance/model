"""Measure public-catalogue cold builds, incremental refresh and indexed lookups."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter_ns

from gefi_model.adapters.repo.charts import ChartRepository
from gefi_model.adapters.repo.git import Git


def milliseconds(started: int) -> float:
    return (perf_counter_ns() - started) / 1e6


def timings(samples: list[float]) -> dict[str, float | int]:
    return {
        "runs": len(samples),
        "p50_ms": round(median(samples), 3),
        "p95_ms": round(quantiles(samples, n=100)[94], 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--old", required=True, help="first full product commit")
    parser.add_argument("--new", required=True, help="second full product commit")
    parser.add_argument("--repeat", type=int, default=12)
    args = parser.parse_args()
    if args.repeat < 2:
        parser.error("--repeat must be at least two")
    cold, incremental, repeated, lookup, trace = [], [], [], [], []
    for _ in range(args.repeat):
        reader = ChartRepository(Git(args.repo))
        start = perf_counter_ns()
        fresh = reader.build(args.new)
        cold.append(milliseconds(start))
        cold_work = asdict(reader.stats)

        reader = ChartRepository(Git(args.repo))
        reader.build(args.old)
        start = perf_counter_ns()
        current = reader.build(args.new)
        incremental.append(milliseconds(start))
        incremental_work = asdict(reader.stats)
        start = perf_counter_ns()
        reader.build(args.new)
        repeated.append(milliseconds(start))
        repeated_work = asdict(reader.stats)
        assert fresh.coverage() == current.coverage()
        assert fresh.search(model="GF-M04", limit=100) == current.search(model="GF-M04", limit=100)

    for _ in range(2_000):
        start = perf_counter_ns()
        results = current.search(model="GF-M04", series="later", concept="maturity")
        lookup.append(milliseconds(start))
        start = perf_counter_ns()
        assert current.cell("GF-M04", "curve-by-maturity", "later", 0)["status"] == "verified"
        trace.append(milliseconds(start))
        assert results
    result = {
        "previous": args.old,
        "product_commit": args.new,
        "cold": timings(cold) | cold_work,
        "incremental": timings(incremental) | incremental_work,
        "unchanged": timings(repeated) | repeated_work,
        "lookup": timings(lookup),
        "cell_trace": timings(trace),
        "coverage": current.coverage(),
    }
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
