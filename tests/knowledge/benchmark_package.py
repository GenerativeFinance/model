"""Measure packages for 1, 15 and 92 definitions: `uv run python tests/knowledge/benchmark_package.py`. All invented."""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from knowledge.package_cases import PURPOSE, SOUND, Bench
from knowledge.test_datasets import A

from gefi_model.knowledge.package import Held


def measure(count: int) -> dict[str, object]:
    bench = Bench()
    for number in range(4, count + 1):
        bench.product.add(f"plan{number}", {})
    bench.compiler = bench.reader()
    listed = []
    for name, card in list(bench.compiler.library.cards.items())[:count]:
        version = card.engines[0].version
        slots = bench.slots.model_copy(update={"model_id": name, "engine_version": version})
        listed.append((bench.assembly(model=name, engine_version=version), slots))
    cold, kept = [], []
    for assembly, slots in listed:
        start = time.perf_counter()
        made = bench.compiler.package(assembly, slots, A, PURPOSE, SOUND)
        cold.append(time.perf_counter() - start)
        kept.append(Held(bench.compiler, made, assembly, slots, A))
    first = time.perf_counter()
    for item in kept:
        item.problems("retrieval")
    again = []
    for _ in range(20):
        start = time.perf_counter()
        for item in kept:
            item.problems("retrieval")
        again.append(time.perf_counter() - start)
    bench.desk.research.revoke("source:guide", actor="rights-officer", reason="withdrawn")
    start = time.perf_counter()
    ended = sum(item.problems("retrieval") == ["package_changed"] for item in kept)
    after = time.perf_counter() - start
    return {
        "packages": len(kept),
        "compile_ms_each": round(statistics.median(cold) * 1000, 2),
        "compile_ms_all": round(sum(cold) * 1000, 1),
        "status_us_each": round(statistics.median(again) / len(kept) * 1e6),
        "first_status_ms_all": round((start - first - sum(again)) * 1000, 1),
        "status_after_withdrawal_ms_all": round(after * 1000, 1),
        "ended_by_withdrawal": ended,
    }


if __name__ == "__main__":
    for size in (1, 15, 92):
        sys.stdout.write(json.dumps(measure(size)) + "\n")
