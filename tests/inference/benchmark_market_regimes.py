"""Public synthetic regime comparison and disabled-artifact resource measurements."""

from __future__ import annotations

import json
import resource
import sys
import tracemalloc
from time import perf_counter_ns, process_time_ns
from typing import Any

from inference.regime_cases import fixture

from gefi_model.canonical import canonical_bytes
from gefi_model.routing.regimes.candidates import Candidate, Control, ForwardFilter, Learner
from gefi_model.routing.regimes.experiment import evaluate, history


def benchmark() -> dict[str, Any]:
    plan, tapes = fixture()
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
    timing = []
    for name in ("threshold", "persistence", "pooled", "filtered"):
        samples = []
        accepted = 0
        cpu = 0
        peak = 0
        for tape in tapes:
            rows = tuple(
                row
                for slot, row in history(tape, plan.features).items()
                if slice_.test_start <= slot < slice_.test_stop
            )
            action = {
                "threshold": Control(plan.settings, False).push,
                "persistence": Control(plan.settings, True).push,
                "pooled": fit.push,
                "filtered": ForwardFilter(fit).push,
            }[name]
            for row in rows:
                cpu_start, wall_start = process_time_ns(), perf_counter_ns()
                result = action(row)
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
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "study_cpu_ms": round(study_ms, 2),
        "peak_process_rss_mib": round(rss, 2),
        "arms": timing,
        "study_sha256": report["study_sha256"],
        "predictions_sha256": report["predictions_sha256"],
        "groups": report["groups"],
    }


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
