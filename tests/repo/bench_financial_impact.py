"""Measure warm dependency batches and refreshes over two hydrated product snapshots."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter_ns

from gefi_model.adapters.repo.charts import ChartRepository
from gefi_model.adapters.repo.financial_impact import EvidenceImpact
from gefi_model.adapters.repo.git import Git


def timing(samples: list[int]) -> dict[str, int | float]:
    return {
        "runs": len(samples),
        "p50_ms": median(samples) / 1e6,
        "p95_ms": quantiles(samples, n=20, method="inclusive")[18] / 1e6,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--previous", required=True, help="older product commit with chart catalogue inputs")
    args = parser.parse_args()
    cold, refresh, same = [], [], []
    for _ in range(5):
        git = Git(args.repo)
        reader = ChartRepository(git)
        started = perf_counter_ns()
        chart = reader.build(args.sha)
        cold.append(perf_counter_ns() - started)
        cold_work = asdict(reader.stats)
        reader = ChartRepository(git)
        reader.build(args.previous)
        started = perf_counter_ns()
        incremental = reader.build(args.sha)
        refresh.append(perf_counter_ns() - started)
        refresh_work = asdict(reader.stats)
        started = perf_counter_ns()
        unchanged = reader.build(args.sha)
        same.append(perf_counter_ns() - started)
        same_work = asdict(reader.stats)
        assert chart.coverage() == incremental.coverage() == unchanged.coverage()
    clock = perf_counter_ns()
    impact = EvidenceImpact.open(reader, args.sha)
    build_impact_ms = (perf_counter_ns() - clock) / 1e6
    paths = impact.paths()
    reads = git.read_blobs
    batch = []
    for offset in range(0, 1000):
        start = offset % (len(paths) - 32)
        group = paths[start : start + 32]
        clock = perf_counter_ns()
        result = impact.lookup(group)
        batch.append(perf_counter_ns() - clock)
        assert [row["path"] for row in result["paths"]] == list(group)
    print(json.dumps({
        "product_commit": args.sha,
        "previous": args.previous,
        "cold_charts": timing(cold) | cold_work,
        "refresh_charts": timing(refresh) | refresh_work,
        "unchanged_charts": timing(same) | same_work,
        "register_and_reverse_index_ms": build_impact_ms,
        "linked_paths": len(paths),
        "warm_path_batch": timing(batch) | {"paths_per_query": 32, "git_blobs_read": git.read_blobs - reads},
    }, indent=2, sort_keys=True))  # fmt: skip


if __name__ == "__main__":
    main()
