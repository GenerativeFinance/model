"""Benchmark the public synthetic finance manifest and registry, offline."""

from __future__ import annotations

import json
import math
import time
import tracemalloc
from statistics import median
from typing import Any

from knowledge.finance_ml_cases import ACCESS, NOW, Clock, Owner, attempts, corpus, score, trial

from gefi_model.adaptation.finance_data import inspect_dataset
from gefi_model.adaptation.finance_registry import FinanceRegistry


def ms(samples: list[int]) -> dict[str, float]:
    return {
        "p50": round(median(samples) / 1e6, 3),
        "p95": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1] / 1e6, 3),
    }


def manifest_build(padding: int) -> dict[str, Any]:
    tracemalloc.start()
    start = time.perf_counter_ns()
    dataset, guard, _ = corpus(padding=padding)
    identity = dataset.identity()
    build = time.perf_counter_ns() - start
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    reader = Owner(Clock())
    start = time.perf_counter_ns()
    assert inspect_dataset(dataset, ACCESS, NOW, reader, guard).allowed
    audit = time.perf_counter_ns() - start
    assert dataset.identity() == identity
    return {"rows": len(dataset.rows), "build_ms": round(build / 1e6, 3), "audit_ms": round(audit / 1e6, 3),
            "peak_bytes": peak, "rights_reads": reader.count}  # fmt: skip


def replay() -> dict[str, Any]:
    clock = Clock()
    reader = Owner(clock)
    verified = {}
    timings = []
    with FinanceRegistry(":memory:", clock=clock) as book:
        for case in ("normal", "reversal"):
            dataset, guard, raw = corpus(case)
            plan = trial(dataset)
            name = book.register(ACCESS, dataset, plan)
            original = score(dataset, raw)
            for _ in range(50):
                start = time.perf_counter_ns()
                assert score(dataset, raw) == original
                timings.append(time.perf_counter_ns() - start)
            for item in attempts(dataset, raw):
                assert book.note_preflight(ACCESS, name, item.configuration, reader, guard).allowed
                book.record(ACCESS, name, item)
            history = book.history(ACCESS, name, reader, guard)
            assert len(history) == 3
            verified[case] = {"baseline_loss": str(original[0]), "candidate_loss": str(original[1]),
                              "artifact_bytes": sum(row.artifact_bytes for row in history)}  # fmt: skip
        lookup = []
        pin = dataset.inputs["raw"].subject
        for _ in range(100):
            start = time.perf_counter_ns()
            assert book.affected(ACCESS, pin) == (name,)
            lookup.append(time.perf_counter_ns() - start)
        reader.revoked.add(pin.identity)
        start = time.perf_counter_ns()
        assert "training_rights_denied" in book.preflight(ACCESS, name, reader, guard).reasons
        invalidation = time.perf_counter_ns() - start
    return {"trials": verified, "score_ms": ms(timings), "target_lookup_ms": ms(lookup),
            "target_recheck_ms": round(invalidation / 1e6, 3)}  # fmt: skip


def main() -> None:
    print(json.dumps({"integration": "mock", "builds": [manifest_build(n) for n in (0, 1000, 5000)],
                      "replay": replay()}, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
