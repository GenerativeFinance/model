"""Measure and replay bounded synthetic transmission paths without evaluating graph edges."""

from __future__ import annotations

import argparse
import json
import math
import time
import tracemalloc
from decimal import Decimal
from statistics import median
from typing import Any

from knowledge.financial_graph_cases import ACCESS, CATALOGUE_SIZE, PRODUCT, build, explain_query, transmission_world


def run(size: int, repeat: int) -> dict[str, Any]:
    nodes, edges, owner = transmission_world(size)
    rate_request = explain_query("inflation", "cash-flow", max_nodes=512)
    trade_request = explain_query("fx", "cash-flow")
    equity_request = explain_query("fiscal-spending", "equity-value", max_nodes=512)
    tracemalloc.start()
    start = time.perf_counter_ns()
    reader = build(nodes, edges, owner)
    build_ms = (time.perf_counter_ns() - start) / 1e6
    base = reader.explain(ACCESS, rate_request)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    timings = []
    calls = []
    for _ in range(repeat):
        before = owner.reads
        started = time.perf_counter_ns()
        again = reader.explain(ACCESS, rate_request)
        timings.append((time.perf_counter_ns() - started) / 1e6)
        calls.append(owner.reads - before)
        assert again == base
    assert build(reversed(nodes), reversed(edges), owner).explain(ACCESS, rate_request) == base

    trade = reader.explain(ACCESS, trade_request)
    equity = reader.explain(ACCESS, equity_request)
    rejected = reader.explain(ACCESS, explain_query("inflation", "unverified-real-cash"))
    assert not rejected.paths
    assert any(gap.link == "missing-deflator" and gap.reason == "missing_bridge" for gap in rejected.gaps)

    owner.denied.add("bank-facility-schedule")
    before = owner.reads
    start = time.perf_counter_ns()
    revised = reader.explain(ACCESS, rate_request)
    invalidation_ms = (time.perf_counter_ns() - start) / 1e6
    invalidation_reads = owner.reads - before
    assert revised.paths == base.paths[:1]
    assert reader.explain(ACCESS, trade_request) == trade

    return {
        "catalogue_models": size,
        "nodes": len(nodes),
        "links": len(edges),
        "traversal": {
            "visited_nodes": base.visited_nodes,
            "examined_links": base.examined_links,
            "paths": len(base.paths),
            "longest_path": max(len(path.steps) for path in base.paths),
            "feedback": [loop.to_wire() for loop in base.feedback],
            "latency_p50_ms": round(median(timings), 3),
            "latency_p95_ms": round(sorted(timings)[math.ceil(len(timings) * 0.95) - 1], 3),
            "rights_reads": max(calls),
        },
        "build_ms": round(build_ms, 3),
        "build_and_first_query_peak_bytes": peak,
        "reversed_order_consistent": True,
        "targeted_invalidation": {
            "withdrawn_paths": len(base.paths) - len(revised.paths),
            "preserved_paths": len(revised.paths),
            "independent_trade_path_unchanged": True,
            "latency_ms": round(invalidation_ms, 3),
            "rights_reads": invalidation_reads,
        },
        "examples": {
            "rate_to_cash_flow": [[step.id for step in path.steps] for path in base.paths],
            "fx_to_cash_flow": [step.id for step in trade.paths[0].steps],
            "fiscal_to_equity_value": [step.id for step in equity.paths[0].steps],
            "nominal_to_real_gap": next(gap.to_wire() for gap in rejected.gaps if gap.link == "missing-deflator"),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalogue-size", nargs="+", type=int, default=[CATALOGUE_SIZE])
    parser.add_argument("--repeat", type=int, default=50)
    args = parser.parse_args()
    if args.repeat < 1 or any(not 5 <= number <= 400 for number in args.catalogue_size):
        parser.error("use positive repetitions and catalogue sizes from 5 to 400")

    # Arithmetic is an independently specified fixture. The graph supplies explanation paths only.
    debt = Decimal("12000000")
    invoice = Decimal("100000")
    before_interest, after_interest = (debt * Decimal(rate) / 12 for rate in ("0.05", "0.06"))
    before_invoice, after_invoice = (invoice * Decimal(rate) for rate in ("1.10", "1.20"))
    print(json.dumps({
        "integration": "mock",
        "catalogue_commit": PRODUCT,
        "repetitions": args.repeat,
        "illustrative_financials": {
            "unchanged_floating_principal_usd": str(debt),
            "monthly_interest_before_after_usd": [str(before_interest), str(after_interest)],
            "unhedged_eur_invoice": str(invoice),
            "invoice_cost_before_after_usd": [str(before_invoice), str(after_invoice)],
        },
        "runs": [run(size, args.repeat) for size in args.catalogue_size],
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
