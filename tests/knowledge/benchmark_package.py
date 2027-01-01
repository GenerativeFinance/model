"""Measure packages for 1, 15 and 92 definitions: `uv run python tests/knowledge/benchmark_package.py`. All invented."""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))

from knowledge.package_cases import PURPOSE, SOUND, Bench
from knowledge.test_datasets import A
from knowledge_support import source

from gefi_model.knowledge.package import Compiler, Held, KnowledgePackage


class MeteredCompiler(Compiler):
    calls = 0

    def package(self, *args: Any, **kwargs: Any) -> KnowledgePackage:
        self.calls += 1
        return super().package(*args, **kwargs)


def measure(count: int, *, research_only: bool = False) -> dict[str, object]:
    bench = Bench()
    declared: dict[str, Any] = {}
    if research_only:
        declared = {"horizon": "12 months", "rounding": "half-even", "missingValues": "refused"}
        for model in bench.product.models[1:]:
            path = model["versions"][0]["declaration"]["path"]
            bench.product.put(path, {**json.loads(bench.product.files[path]), **declared})
        bench.claim("cash-from-guide", "guide")
        bench.knowledge = [("cash_basis", "cash-from-guide") if key == "cash_basis" else (key, name)
                           for key, name in bench.knowledge]  # fmt: skip
    bench.desk.research.register_source(source("unrelated-drive-file", system="drive"))
    for number in range(4, count + 1):
        bench.product.add(f"plan{number}", {"body": declared})
    compiler = MeteredCompiler(bench.product.library(), bench.desk.data, lambda: bench.grants)
    bench.compiler = compiler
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
        if research_only:
            assert made.complete, made.problems
        kept.append(Held(bench.compiler, made, assembly, slots, A))
    first = time.perf_counter()
    for item in kept:
        item.problems("retrieval")
    first_status = time.perf_counter() - first
    again = []
    for _ in range(20):
        start = time.perf_counter()
        for item in kept:
            item.problems("retrieval")
        again.append(time.perf_counter() - start)
    bench.desk.research.mark_unavailable("unrelated-drive-file", actor="importer")
    calls = compiler.calls
    start = time.perf_counter()
    for item in kept:
        denied = item.problems("retrieval")
        if research_only:
            assert not denied, denied
    unrelated = time.perf_counter() - start
    unrelated_calls = compiler.calls - calls
    bench.desk.research.revoke("source:guide", actor="rights-officer", reason="withdrawn")
    start = time.perf_counter()
    ended = sum(item.problems("retrieval") == ["package_changed"] for item in kept)
    after = time.perf_counter() - start
    if research_only:
        assert ended == len(kept)
    return {
        "packages": len(kept),
        "research_only": research_only,
        "compile_ms_each": round(statistics.median(cold) * 1000, 2),
        "compile_ms_all": round(sum(cold) * 1000, 1),
        "status_us_each": round(statistics.median(again) / len(kept) * 1e6),
        "first_status_ms_all": round(first_status * 1000, 1),
        "unrelated_change_ms_all": round(unrelated * 1000, 1),
        "unrelated_recompilations": unrelated_calls,
        "status_after_withdrawal_ms_all": round(after * 1000, 1),
        "ended_by_withdrawal": ended,
    }


if __name__ == "__main__":
    for size in (1, 15, 92):
        sys.stdout.write(json.dumps(measure(size, research_only="--research-only" in sys.argv)) + "\n")
