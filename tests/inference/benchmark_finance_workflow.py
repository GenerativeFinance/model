"""Measure the synthetic GF-M76 linked workflow without any tool execution."""

from __future__ import annotations

import argparse
import json
import tracemalloc
from fractions import Fraction
from statistics import median
from time import perf_counter_ns

from inference.test_finance import CATALOGUE, FRESH, NOW, UNTIL, Grants, ask
from inference.test_finance_workflow import run_wacc, setup

from gefi_model.adapters.inference.profiling.canon import percentile
from gefi_model.routing import finance_workflow as workflow
from gefi_model.routing.finance_workflow_types import Amount
from gefi_model.routing.institutional import plan as unlinked_plan


def latency(samples: list[int]) -> dict[str, float]:
    tail = percentile(samples, 950)
    assert tail is not None
    return {"p50_us": round(median(samples) / 1000, 3), "p95_us": round(tail / 1000, 3)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=100, choices=range(1, 1001), metavar="1-1000")
    args = parser.parse_args()
    host, wanted, design = setup()
    _, upstream = run_wacc(host, wanted, design)
    (valuation,) = host.advance(wanted, design, {"wacc": (upstream,)}).ready
    rate = Fraction(valuation.inputs["discount_rate"].amount) / 100
    independent = -100 + 108 / (1 + rate)
    engine = {"npv": Amount(amount="0.00", unit="EUR")}
    downstream = host.receive(valuation, engine, {"npv": Amount(amount=str(independent), unit="EUR")})
    data: dict[str, tuple[str, ...]] = {"npv": (downstream,), "wacc": (upstream,)}
    traditional = unlinked_plan(
        [ask("Calculate WACC; then calculate NPV using that rate.")], catalogue=CATALOGUE,
        grants=Grants(), vintages=FRESH, now=NOW, expires_at=UNTIL,
        proposed_by="benchmark", budget={"calls": 3, "milliseconds": 15000, "microusd": 0},
    )  # fmt: skip
    assert traditional["state"] == "clarify"

    times: dict[str, list[int]] = {state: [] for state in ("first_proposal", "linked_proposal", "verified_summary")}
    signatures: set[str] = set()
    for _ in range(args.repeats):
        start = perf_counter_ns()
        assert host.advance(wanted, design, {}).state == "ready"
        times["first_proposal"].append(perf_counter_ns() - start)
        start = perf_counter_ns()
        assert host.advance(wanted, design, {"wacc": (upstream,)}).state == "ready"
        times["linked_proposal"].append(perf_counter_ns() - start)
        start = perf_counter_ns()
        final = host.advance(wanted, design, data)
        times["verified_summary"].append(perf_counter_ns() - start)
        assert final.state == "complete"
        signatures.add(workflow.identity(final))
    tracemalloc.start()
    final = host.advance(wanted, design, data)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(signatures) == 1
    assert final.spent is not None
    print(json.dumps({
        "integration": "mock", "repeats": args.repeats, "receipt_sha256": signatures.pop(),
        "legacy_reason": traditional["reason"], "workflow_state": final.state,
        "peak_bytes": peak, "executed": final.executed, "authoritative": final.authoritative,
        "receipt_usage": final.spent.to_wire(), "live_cost_microusd": None,
        "latency": {name: latency(values) for name, values in times.items()},
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
