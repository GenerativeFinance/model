"""Benchmark the public synthetic finance manifest and registry, offline."""

from __future__ import annotations

import json
import math
import time
import tracemalloc
from statistics import median
from typing import Any

from knowledge.finance_ml_cases import ACCESS, BASE, ML, NOW, Clock, Owner, attempts, corpus, score, trial

from gefi_model.adaptation.finance_data import inspect_dataset
from gefi_model.adaptation.finance_registry import FinanceRegistry, Plan, methodology_digest
from gefi_model.adaptation.portfolio import Candidate, Limits
from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.policy import Refused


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
    timings, history_timings, decision_timings = [], [], []
    limits = Limits(approval=None, most_cost_ratio_percent=100)
    baseline = Candidate(
        approach="deterministic_lookup", manifest_digest=BASE, author=ACCESS.principal, evaluator=None,
        results={}, effort={}, shared_families=0, evidence_expires_at="2026-03-20T00:00:00Z",
        integration=Integration.MOCK,
    )  # fmt: skip
    candidate = baseline.model_copy(update={"approach": "small_classifier", "manifest_digest": ML})
    with FinanceRegistry(":memory:", clock=clock) as book:
        for case in ("normal", "reversal"):
            dataset, guard, raw = corpus(case)
            plan = Plan.model_validate(trial(dataset).to_wire() | {"portfolio_limits": digest(limits.to_wire())})
            name = book.register(ACCESS, dataset, plan)
            methodology = methodology_digest(dataset, plan)

            def read_methodology(*_: object, method: str = methodology) -> str:
                return method

            original = score(dataset, raw)
            for _ in range(50):
                start = time.perf_counter_ns()
                assert score(dataset, raw) == original
                timings.append(time.perf_counter_ns() - start)
            for item in attempts(dataset, raw):
                assert book.note_preflight(ACCESS, name, item.configuration, reader, guard).allowed
                book.record(ACCESS, name, item)
            results = set()
            for _ in range(20):
                start = time.perf_counter_ns()
                history = book.history(ACCESS, name, reader, guard, read_methodology=read_methodology)
                history_timings.append(time.perf_counter_ns() - start)
                start = time.perf_counter_ns()
                decision = book.decide(
                    ACCESS, name, read=reader, guard=guard, baseline=baseline, candidate=candidate, limits=limits,
                    read_methodology=read_methodology,
                )  # fmt: skip
                decision_timings.append(time.perf_counter_ns() - start)
                assert decision.outcome == "no_go"
                assert not decision.effective
                results.add(digest(decision.to_wire()))
            assert len(results) == 1
            assert len(history) == 3
            verified[case] = {"baseline_loss": str(original[0]), "candidate_loss": str(original[1]),
                              "artifact_bytes": sum(row.artifact_bytes for row in history),
                              "attempts": len(history), "decision_sha256": results.pop()}  # fmt: skip
        lookup = []
        pin = dataset.inputs["raw"].subject
        for _ in range(100):
            start = time.perf_counter_ns()
            assert book.affected(ACCESS, pin) == (name,)
            lookup.append(time.perf_counter_ns() - start)
        reader.revoked.add(pin.identity)
        start = time.perf_counter_ns()
        try:
            book.history(ACCESS, name, reader, guard, read_methodology=read_methodology)
        except Refused as error:
            if error.code != "finance_history_not_current":
                raise
        else:
            raise AssertionError("withdrawn history was released")
        invalidation = time.perf_counter_ns() - start
    return {"trials": verified, "score_ms": ms(timings), "target_lookup_ms": ms(lookup),
            "history_ms": ms(history_timings), "decision_ms": ms(decision_timings),
            "target_recheck_ms": round(invalidation / 1e6, 3)}  # fmt: skip


def main() -> None:
    print(json.dumps({"integration": "mock", "builds": [manifest_build(n) for n in (0, 1000, 5000)],
                      "replay": replay()}, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
