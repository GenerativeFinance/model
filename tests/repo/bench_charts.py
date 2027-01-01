"""Measure public-catalogue cold builds, incremental refresh and indexed lookups."""

from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from repo.chart_cases import FILE, MODEL, SOURCE, VIEW, nested_tree, register_versions
from repo.support import Repo

from gefi_model.adapters.repo.charts import ChartRepository
from gefi_model.adapters.repo.git import Git


def milliseconds(started: int) -> float:
    return (perf_counter_ns() - started) / 1e6


def timings(samples: list[float]) -> dict[str, float | int]:
    return {
        "runs": len(samples),
        "p50_ms": round(median(samples), 3),
        "p95_ms": round(quantiles(samples, n=100, method="inclusive")[94], 3),
    }


def targeted(repeat: int) -> dict[str, object]:
    with TemporaryDirectory(prefix="gefi-chart-bench-") as folder:
        repo = Repo(Path(folder))
        files = nested_tree()
        first = repo.commit("initial", files | register_versions(files, ("yield-1.0.0",)))
        version = repo.commit("register version", register_versions(files, ("yield-1.0.0", "yield-2.0.0")))
        changed = nested_tree("7.60")
        edited = repo.commit("source changed", {SOURCE: changed[SOURCE]})
        regenerated = repo.commit("regenerate chart", {FILE: changed[FILE]})
        removed = repo.commit("remove source", {SOURCE: None})
        queue = {"version": version, "source_edit": edited, "regenerated": regenerated, "source_removal": removed}
        samples: dict[str, list[float]] = {name: [] for name in queue}
        work: dict[str, dict[str, int]] = {}
        for _ in range(repeat):
            chart = ChartRepository(Git(repo.path))
            chart.build(first)
            for name, commit in queue.items():
                start = perf_counter_ns()
                incremental = chart.build(commit)
                samples[name].append(milliseconds(start))
                work[name] = asdict(chart.stats)
                clean = ChartRepository(Git(repo.path)).build(commit)
                assert clean.cells(MODEL, VIEW, ("late", "yield"), 0, 3) == incremental.cells(
                    MODEL,
                    VIEW,
                    ("late", "yield"),
                    0,
                    3,
                )
                assert clean.coverage() == incremental.coverage()
        return {name: timings(ms) | work[name] for name, ms in samples.items()}


def command_batches(repo: Path, sha: str, repeat: int) -> dict[str, object]:
    """Compare the same eight exact cells through fresh CLI processes."""
    cli = [sys.executable, "-m", "gefi_model", "chart-index"]
    options = ["--repo", str(repo), "--sha", sha, "--model", "GF-M04", "--chart", "curve-by-maturity"]
    separate, batches = [], []
    fields = ("today", "later")

    def run(action: str, *args: str) -> dict[str, object]:
        done = subprocess.run([*cli, action, *options, *args], capture_output=True, check=True, timeout=120)
        document: dict[str, object] = json.loads(done.stdout)
        return document

    for _ in range(repeat):
        start = perf_counter_ns()
        batch = run("cells", "--start", "0", "--stop", "4", "--select", fields[0], "--select", fields[1])
        batches.append(milliseconds(start))
        start = perf_counter_ns()
        cells = [run("cell", "--series", field, "--row", str(row)) for row in range(4) for field in fields]
        separate.append(milliseconds(start))
        assert batch["cells"] == cells
    return {"cells": 8, "eight_commands": timings(separate), "one_batch_command": timings(batches)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--old", required=True, help="first full product commit")
    parser.add_argument("--new", required=True, help="second full product commit")
    parser.add_argument("--repeat", type=int, default=12)
    parser.add_argument(
        "--cli-rounds", type=int, default=0, help="also measure fresh CLI invocations (0 or at least 2)"
    )
    args = parser.parse_args()
    if args.repeat < 2:
        parser.error("--repeat must be at least two")
    if args.cli_rounds < 0 or args.cli_rounds == 1:
        parser.error("--cli-rounds must be zero or at least two")
    cold, incremental, repeated, lookup, trace, batch = [], [], [], [], [], []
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
        start = perf_counter_ns()
        assert current.cells("GF-M04", "curve-by-maturity", ("today", "later"), 0, 4)["status"] == "complete"
        batch.append(milliseconds(start))
        assert results
    result = {
        "previous": args.old,
        "product_commit": args.new,
        "cold": timings(cold) | cold_work,
        "incremental": timings(incremental) | incremental_work,
        "unchanged": timings(repeated) | repeated_work,
        "lookup": timings(lookup),
        "cell_trace": timings(trace),
        "eight_cell_batch": timings(batch),
        "coverage": current.coverage(),
        "targeted_synthetic": targeted(args.repeat),
        "cli_batches": command_batches(args.repo, args.new, args.cli_rounds) if args.cli_rounds else None,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // (1024 if sys.platform == "darwin" else 1),
    }
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
