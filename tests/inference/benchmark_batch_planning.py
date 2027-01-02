"""Measure UTF-8 budgeting on synthetic ASCII and multilingual text, without a model."""

from __future__ import annotations

import argparse
import json
import time
import tracemalloc

from gefi_model.adapters.inference import batches
from gefi_model.adapters.inference.profiling.canon import Record, digest


def measure(task: str, items: int, width: int, alphabet: str, rounds: int) -> Record:
    pattern = "AUD,period,EUR 0,2026-01-01\n" if alphabet == "ascii" else "JPY 円,期間,käyttö,円\n"
    texts = tuple((f"{index} " + pattern * (width // len(pattern) + 1))[:width] for index in range(items))
    query = None if task == "embedding" else pattern

    def count() -> batches.Plan:
        return batches.plan(task, texts, width * 4 + 128, query)

    expected = count()
    elapsed = []
    for _ in range(rounds):
        start = time.perf_counter_ns()
        found = count()
        elapsed.append(time.perf_counter_ns() - start)
        assert found == expected
    elapsed.sort()
    tracemalloc.start()
    try:
        count()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return {
        "task": task,
        "items": items,
        "characters_per_text": width,
        "alphabet": alphabet,
        "batches": len(expected.parts),
        "tokens_reserved": expected.tokens,
        "input_bytes": expected.bytes,
        "plan_digest": digest("synthetic-batch-plan.v1", [[list(part) for part in expected.parts], *expected[2:]]),
        "p50_us": elapsed[rounds // 2] / 1000,
        "p95_us": elapsed[(rounds * 95 - 1) // 100] / 1000,
        "planning_peak_python_bytes": peak,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=101)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    print(
        json.dumps(
            [
                measure(task, size, width, alphabet, args.rounds)
                for task in ("embedding", "reranking")
                for size, width in ((16, 512), (256, 4096), (64, 65536))
                for alphabet in ("ascii", "multilingual")
            ],
            indent=2,
        )
    )
