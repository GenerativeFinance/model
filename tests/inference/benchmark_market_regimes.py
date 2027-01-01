"""Public synthetic regime comparison and disabled-artifact resource measurements."""

from __future__ import annotations

import argparse
import json
import resource
import sys
import tracemalloc
from time import perf_counter_ns, process_time_ns
from typing import Any

from inference.regime_cases import fixture, transfer_fixture

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.routing.regimes.candidates import Candidate, Control, ForwardFilter, Learner, Prediction
from gefi_model.routing.regimes.experiment import evaluate, history
from gefi_model.routing.regimes.features import FeaturePlan


def benchmark(*, transfer: bool = False, length: int | None = None) -> dict[str, Any]:
    plan, tapes = transfer_fixture(length or 360) if transfer else fixture(length or 180)
    start = process_time_ns()
    report = evaluate(plan, tapes)
    study_ms = (process_time_ns() - start) / 1e6
    artifact = next(
        Candidate.model_validate_json(canonical_bytes(item))
        for item in report["candidates"]
        if item["partition"] == "held_time" and item["method"] == "regularized_softmax"
    )
    fit = Learner.from_fit(artifact.parameters, plan.settings)
    slice_ = plan.folds[-1]
    started = process_time_ns()
    histories = [history(tape, plan.features) for tape in tapes]
    features_ms = (process_time_ns() - started) / 1e6
    missing = Prediction(None, None, "missing")
    timing = []
    for name in ("threshold", "persistence", "pooled", "filtered"):
        samples = []
        accepted = 0
        cpu = 0
        peak = 0
        for observed in histories:
            rows = tuple(observed.get(slot) for slot in range(slice_.test_start, slice_.test_stop))
            action = {
                "threshold": Control(plan.settings, False).push,
                "persistence": Control(plan.settings, True).push,
                "pooled": fit.push,
                "filtered": ForwardFilter(fit).push,
            }[name]
            for row in rows:
                cpu_start, wall_start = process_time_ns(), perf_counter_ns()
                result = action(row) if row is not None else missing
                samples.append(perf_counter_ns() - wall_start)
                cpu += process_time_ns() - cpu_start
                accepted += result.state is not None
            memory_action = {
                "threshold": Control(plan.settings, False).push,
                "persistence": Control(plan.settings, True).push,
                "pooled": fit.push,
                "filtered": ForwardFilter(fit).push,
            }[name]
            tracemalloc.start()
            for row in rows:
                if row is not None:
                    memory_action(row)
            _, held_peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            peak = max(held_peak, peak)
        samples.sort()
        timing.append(
            {
                "arm": name,
                "attempts": len(samples),
                "accepted": accepted,
                "p95_wall_us": round(samples[(95 * len(samples) + 99) // 100 - 1] / 1000, 3),
                "cpu_us_per_accepted": round(cpu / accepted / 1000, 3) if accepted else None,
                "peak_scoring_bytes": peak,
                "artifact_bytes": {
                    "threshold": len(canonical_bytes(plan.settings.to_wire())),
                    "persistence": len(canonical_bytes(plan.settings.to_wire())),
                    "pooled": len(canonical_bytes(artifact.to_wire())),
                    "filtered": len(
                        canonical_bytes(artifact.model_copy(update={"method": "causal_change_filter"}).to_wire())
                    ),
                }[name],
            }
        )
    ablation = None
    if transfer:
        legacy = plan.model_copy(update={"features": FeaturePlan(window=plan.features.window)})
        started = process_time_ns()
        comparison = evaluate(legacy, tapes)
        ablation = {
            "manifest": legacy.to_wire(),
            "cpu_ms": round((process_time_ns() - started) / 1e6, 2),
            "evidence_sha256": digest(comparison),
            "report": comparison,
        }
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "study_cpu_ms": round(study_ms, 2),
        "feature_cpu_ms": round(features_ms, 2),
        "peak_process_rss_mib": round(rss, 2),
        "arms": timing,
        "study_sha256": report["study_sha256"],
        "predictions_sha256": report["predictions_sha256"],
        "groups": report["groups"],
        "manifest": plan.to_wire(),
        "evidence_sha256": digest(report),
        "report": report,
        "legacy_feature_ablation": ablation,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transfer", action="store_true", help="Run the weak-label and market-convention stress study")
    parser.add_argument("--length", type=int, choices=(180, 360, 720), help="Scheduled slots per market")
    args = parser.parse_args()
    print(json.dumps(benchmark(transfer=args.transfer, length=args.length), indent=2))
