"""Measure the llama.cpp wire decoder with generated float32 vectors and no server."""

from __future__ import annotations

import base64
import hashlib
import json
import random
from array import array
from statistics import median
from time import perf_counter_ns

from gefi_model.adapters.inference.batches import BATCH_ITEMS, MAX_DIMENSIONS
from gefi_model.adapters.inference.llama_cpp import _vector


def measure(dimensions: int, rounds: int = 21) -> dict[str, int | float | str]:
    rng = random.Random(4837)  # noqa: S311 - fixed synthetic float inputs
    rows = BATCH_ITEMS["embedding"]
    payload = tuple(
        base64.b64encode(array("f", (rng.uniform(-1, 1) for _ in range(dimensions)))).decode("ascii")
        for _ in range(rows)
    )
    expected = [[round(value * 1_000_000) for value in array("f", base64.b64decode(row))] for row in payload]
    samples = []
    for _ in range(rounds):
        start = perf_counter_ns()
        result = [_vector(row) for row in payload]
        samples.append(perf_counter_ns() - start)
        if result != expected:
            raise RuntimeError("decoder changed a scaled value")
    samples.sort()
    return {
        "dimensions": dimensions, "vectors": rows, "rounds": rounds,
        "p50_ms": round(median(samples) / 1e6, 3),
        "p95_ms": round(samples[(95 * rounds + 99) // 100 - 1] / 1e6, 3),
        "wire_sha256": hashlib.sha256("".join(payload).encode()).hexdigest(),
        "result_sha256": hashlib.sha256(json.dumps(expected, separators=(",", ":")).encode()).hexdigest(),
    }  # fmt: skip


if __name__ == "__main__":
    print(json.dumps({"integration": "mock", "runs": [measure(size) for size in (128, 768, MAX_DIMENSIONS)]}, indent=2))
