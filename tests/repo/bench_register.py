"""Measure Git-object register reads in a fresh and reused reader. No product code runs."""

from __future__ import annotations

import argparse
import json
import statistics
import time
import tracemalloc

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.register import read
from gefi_model.canonical import digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="read-only Git mirror with the referenced objects present")
    parser.add_argument("--commit", required=True)
    parser.add_argument("--rounds", default=5, type=int)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    warm = Git(args.repo)
    expected = digest(read(warm, args.commit))
    findings = {}
    for case in ("cold", "warm"):
        times, calls = [], []
        for _ in range(args.rounds):
            git = warm if case == "warm" else Git(args.repo)
            before, start = git.read_blobs, time.perf_counter_ns()
            held = read(git, args.commit)
            times.append((time.perf_counter_ns() - start) / 1e6)
            calls.append(git.read_blobs - before)
            assert digest(held) == expected
        git = warm if case == "warm" else Git(args.repo)
        tracemalloc.start()
        held = read(git, args.commit)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert digest(held) == expected
        findings[case] = {
            "p50_ms": round(statistics.median(times), 3), "max_ms": round(max(times), 3),
            "peak_traced_bytes": peak, "blobs_requested": max(calls),
        }  # fmt: skip
    print(json.dumps({
        "commit": args.commit, "basis": "local Git objects, read-only", "rounds": args.rounds,
        "sha256": expected, "runs": findings,
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
