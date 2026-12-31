"""Measure the synthetic financial graph at the size of the pinned GeFi catalogue."""

from __future__ import annotations

import json
import math
import time
import tracemalloc
from statistics import median

from knowledge.financial_graph_cases import ACCESS, CATALOGUE_SIZE, PRODUCT, build, graph, query


def main() -> None:
    nodes, edges, owner = graph(CATALOGUE_SIZE)
    tracemalloc.start()
    start = time.perf_counter_ns()
    reader = build(nodes, edges, owner)
    build_ms = (time.perf_counter_ns() - start) / 1e6
    impact = reader.impact(ACCESS, query("inflation"))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    timings = []
    for _ in range(50):
        started = time.perf_counter_ns()
        assert reader.impact(ACCESS, query("inflation")).affected == impact.affected
        timings.append((time.perf_counter_ns() - started) / 1e6)
    print(json.dumps({
        "integration": "mock",
        "catalogue_commit": PRODUCT,
        "catalogue_models": CATALOGUE_SIZE,
        "nodes": len(nodes),
        "links": len(edges),
        "visited": impact.visited_nodes,
        "depth": impact.depth,
        "returned_outputs": len(impact.affected),
        "build_ms": round(build_ms, 3),
        "peak_bytes": peak,
        "query_p50_ms": round(median(timings), 3),
        "query_p95_ms": round(sorted(timings)[math.ceil(len(timings) * 0.95) - 1], 3),
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
