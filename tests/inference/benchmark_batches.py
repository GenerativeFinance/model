"""Time the supported embedding and reranking session paths with a deterministic mock backend."""

from __future__ import annotations

import argparse
import json
import platform
import resource
import tempfile
import time
from pathlib import Path
from typing import Any

from inference.test_batches import Counting, opened, words

from gefi_model.adapters.inference.profiling.canon import Refusal, digest

SIZES = (1, 16, 64, 256, 1000)
SCHEMA = "gefi.model.batch-benchmark.v1"


def measure(task: str, size: int, individual: bool, rounds: int) -> dict[str, Any]:
    texts = words(size)
    operations = [[text] for text in texts] if individual else [texts]
    elapsed: list[int] = []
    completed, failed = 0, 0
    result_digest: str | None = None
    with tempfile.TemporaryDirectory() as folder:
        backend = Counting()
        start = time.perf_counter_ns()
        session = opened(Path(folder), backend=backend, task=task)
        setup_us = (time.perf_counter_ns() - start) // 1000
        try:
            for _ in range(rounds):
                rows: list[Any] = []
                start = time.perf_counter_ns()
                try:
                    for part in operations:
                        got = session.embed(part) if task == "embedding" else session.rerank("plain 3", part)
                        rows.extend(got)
                except Refusal:
                    failed += 1
                else:
                    completed += 1
                elapsed.append(time.perf_counter_ns() - start)
                if len(rows) == size:
                    found = digest(SCHEMA, rows)
                    if result_digest is not None and found != result_digest:
                        raise RuntimeError("mock output changed between rounds")
                    result_digest = found
        finally:
            session.unload()
        measured_tokens: int | None = 0
        with session.log.path.open(encoding="utf-8") as receipts:
            for line in receipts:
                batch = json.loads(line).get("batch")
                if batch is not None:
                    reported = batch["measured_tokens"]
                    measured_tokens = (
                        None if measured_tokens is None or reported is None else measured_tokens + reported
                    )
        charged_tokens = session.budget.spent["tokens"]
    elapsed.sort()
    return {
        "schema": SCHEMA,
        "integration": "mock",
        "task": task,
        "items": size,
        "mode": "individual" if individual else "batch",
        "rounds": rounds,
        "completed_workloads": completed,
        "failed_workloads": failed,
        "backend_calls": len(backend.sizes),
        "largest_batch_items": max(backend.sizes, default=0),
        "setup_us": setup_us,
        "p50_us": elapsed[(len(elapsed) - 1) // 2] // 1000,
        "p95_us": elapsed[(len(elapsed) * 95 - 1) // 100] // 1000,
        "items_per_second": completed * size * 10**9 // sum(elapsed),
        "fixture_reported_tokens": measured_tokens,
        "charged_tokens": charged_tokens,
        "process_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if platform.system() == "Darwin" else 1024),
        "accepted_task_cost_microusd": None,
        "output_digest": result_digest,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=("embedding", "reranking"))
    parser.add_argument("size", type=int, choices=SIZES)
    parser.add_argument("mode", choices=("individual", "batch"))
    parser.add_argument("--rounds", type=int, default=9)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    print(json.dumps(measure(args.task, args.size, args.mode == "individual", args.rounds), sort_keys=True))


if __name__ == "__main__":
    main()
