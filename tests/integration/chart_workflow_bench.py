"""Measure the synthetic chart controller from a source or installed package."""

from __future__ import annotations

import json
from statistics import median, quantiles
from time import perf_counter_ns

from gefi_model.controller.chart_rehearsal import ACTOR, MODELS, NOW, FixturePorts
from gefi_model.controller.chart_workflow import ChartWorkflow


def main() -> None:
    cold: list[float] = []
    warm: list[float] = []
    calls = dict.fromkeys(("authorizations", "reads", "routes", "verifications"), 0)
    for i in range(1_000):
        model = MODELS[i % len(MODELS)]
        ports = FixturePorts(model)
        workflow = ChartWorkflow(ports, now=lambda: NOW)
        for timings in (cold, warm):
            start = perf_counter_ns()
            reply = workflow.run(ACTOR, ports.example)
            encoded = reply.canonical()
            timings.append((perf_counter_ns() - start) / 1e6)
            assert encoded
            assert reply.reason == "no_chart" if model == "GF-M76" else reply.status == "answered"
        for name in calls:
            calls[name] += getattr(ports, name)
    print(
        json.dumps(
            {
                "integration": "mock",
                "model_calls": 0,
                "model_tokens": 0,
                "provider_requests": 0,
                "port_calls": calls,
                "cold": {"requests": len(cold), "p50_ms": median(cold), "p95_ms": quantiles(cold, n=100)[94]},
                "replay": {"requests": len(warm), "p50_ms": median(warm), "p95_ms": quantiles(warm, n=100)[94]},
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
