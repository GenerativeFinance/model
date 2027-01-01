"""Measure mixed queue selection and exact bounded context planning with synthetic inputs."""

from __future__ import annotations

import argparse
import json
import platform
import time
import tracemalloc
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from gefi_model.adapters.inference import context
from gefi_model.adapters.inference.capacity.history import SIZES, measure
from gefi_model.adapters.inference.profiling.canon import percentile


def mixed_queue() -> dict[str, Any]:
    rows = []
    for size in SIZES:
        for scan in (True, False):
            with ProcessPoolExecutor(1) as pool:
                rows.append(pool.submit(measure, size, False, mixed=True, scan_pending=scan).result())
    pairs = zip(rows[::2], rows[1::2], strict=True)
    if any(a["answers_digest"] != b["answers_digest"] or a["damage"] or b["damage"] for a, b in pairs):
        raise RuntimeError("paired queue outcomes differ")
    return {
        "integration": "mock",
        "machine": f"{platform.system()} {platform.machine()}",
        "waiting": 500,
        "eligible_waiting": 46,
        "rounds": 40,
        "matching_answers": True,
        "rows": rows,
    }


def context_case(limit: int, rounds: int) -> dict[str, Any]:
    segments = [context.segment("task", [{"role": "user", "content": "measure the selected financial observation"}])]
    segments.extend(context.source(f"source-{i}", " synthetic" * (54 + i % 13), priority=256 - i) for i in range(255))
    reserve = 512
    calls = visits = 0

    def count(messages: list[dict[str, Any]], data_class: str) -> int:
        nonlocal calls, visits
        calls += 1
        visits += sum(len(row["content"].encode()) for row in messages)
        # Exact for the fixture tokenizer and message framing only.
        return sum(4 + len(row["content"].split()) for row in messages)

    def plan() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return context.fit(segments, count=count, context_tokens=limit, output_tokens=reserve)

    latencies = []
    for _ in range(rounds):
        start = time.perf_counter_ns()
        messages, selected = plan()
        latencies.append((time.perf_counter_ns() - start) // 1_000)
    if not latencies:
        raise ValueError("the context benchmark needs at least one sample")
    used_calls, used_bytes = calls // rounds, visits // rounds
    calls = visits = 0
    oracle: list[dict[str, Any]] = []
    for segment in segments:
        candidate = oracle + segment["messages"]
        if count(candidate, "restricted") + reserve > limit:
            break
        oracle = candidate
    if oracle != messages or selected["prompt_tokens"] + reserve > limit:
        raise RuntimeError("context plan differs from the exact prefix control")
    linear_calls, linear_bytes = calls, visits
    tracemalloc.start()
    plan()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return {
        "context_tokens": limit,
        "output_reserve": reserve,
        "kept_segments": len(messages),
        "dropped_segments": len(segments) - len(messages),
        "fixture_prompt_tokens": selected["prompt_tokens"],
        "tokenizer_calls": used_calls,
        "linear_calls": linear_calls,
        "tokenizer_input_bytes": used_bytes,
        "linear_input_bytes": linear_bytes,
        "p50_us": percentile(latencies, 500),
        "p95_us": percentile(latencies, 950),
        "peak_python_bytes": peak,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=("queue", "context"))
    args = parser.parse_args()
    report = (
        mixed_queue()
        if args.workload == "queue"
        else {
            "integration": "mock",
            "tokenizer": "fixture words plus four tokens of framing per message",
            "rows": [context_case(limit, 40) for limit in (8_192, 16_384, 32_768)],
        }
    )
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
