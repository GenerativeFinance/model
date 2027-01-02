"""Measure exact synthetic account reconciliations and bounded policy tracing."""

import argparse
import json
import re
import tracemalloc
from collections.abc import Callable
from functools import partial
from statistics import median, quantiles
from time import perf_counter_ns
from typing import Any

from knowledge.economy_cases import AT, economic_shocks, economy, policy_path

from gefi_model.canonical import digest
from gefi_model.knowledge.economic_accounts import reconcile
from gefi_model.knowledge.economic_graph import EconomicGraph, Transmission


def measure(label: str, workload: Callable[[int], object], count: int = 2_000) -> None:
    samples = []
    for i in range(count):
        start = perf_counter_ns()
        workload(i)
        samples.append((perf_counter_ns() - start) / 1_000_000)
    p95 = quantiles(samples, n=20, method="inclusive")[18]
    print(f"{label} n={count} p50={median(samples):.3f}ms p95={p95:.3f}ms rate={count / sum(samples) * 1000:.0f}/s")


def main() -> None:
    accounts = (economy("island"), economy("mainland"))
    graph = policy_path()
    tracer = Transmission(graph)
    policy = {source.id: source.identity() for source in graph.sources}
    conditions = frozenset(condition for edge in graph.relationships for condition in edge.conditions)
    assert all(reconcile(book)["balanced"] for book in accounts)
    measure("account-replay", lambda i: reconcile(accounts[i % 2]))
    measure("policy-trace", lambda _: tracer.trace("rate", "inflation", at=AT, reviewed=policy, conditions=conditions))
    print("account fixtures:", *(digest(book.to_wire()) for book in accounts))
    print("policy fixture:", digest(graph.to_wire()))


def _timing(workload: Callable[[], object], count: int) -> dict[str, float | int]:
    samples = []
    for _ in range(count):
        start = perf_counter_ns()
        workload()
        samples.append((perf_counter_ns() - start) / 1e6)
    return {"p50_ms": round(median(samples), 3), "p95_ms": round(quantiles(samples, n=20, method="inclusive")[18], 3)}


def _scope(graph: EconomicGraph) -> tuple[dict[str, str], frozenset[str]]:
    return (
        {source.id: source.identity() for source in graph.sources},
        frozenset(condition for edge in graph.relationships for condition in edge.conditions),
    )


def traversal(count: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    wire = policy_path().to_wire()
    for padding in (0, 30, 480):
        if padding:
            for i in range(len(wire["indicators"]) - 5, padding):
                target = f"unused-{i:03}"
                wire["indicators"].append({**wire["indicators"][1], "id": target})
                wire["relationships"].append({**wire["relationships"][0], "id": f"aaa-{i:03}", "target": target})
        graph = EconomicGraph.model_validate_json(json.dumps(wire))
        reviewed, conditions = _scope(graph)
        tracer = Transmission(graph)

        run = partial(tracer.trace, "rate", "inflation", at=AT, reviewed=reviewed, conditions=conditions)
        tracemalloc.start()
        report = run()
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        tight = run(max_edges=32)
        results.append(
            {
                "indicators": len(graph.indicators),
                "relationships": len(graph.relationships),
                "graph_sha256": digest(graph.to_wire()),
                "paths": len(report["paths"]),
                "examined": report["edges_examined"],
                "reachability_edges": report.get("reachability_edges"),
                "paths_at_budget_32": len(tight["paths"]),
                "truncated_at_budget_32": tight["truncated"],
                "peak_traced_bytes": peak,
                **_timing(run, count),
            }
        )
    return results


def retrieval_comparison(count: int) -> dict[str, Any]:
    from gefi_model.knowledge.economic_graph import trace_evidence_hints

    graph = economic_shocks()
    tracer = Transmission(graph)
    reviewed, conditions = _scope(graph)
    documents = {
        "evidence-0": "Policy interest rates affect overnight bank funding costs.",
        "evidence-1": "Funding margins and capital buffers affect bank underwriting standards.",
        "evidence-2": "Changing underwriting standards affects household borrowing and spending.",
        "evidence-3": "Household demand can affect inflation when supply is unchanged.",
        "study-fiscal-demand": "Higher income tax can reduce spending by liquidity-constrained households.",
        "study-fx-import": "Dollar depreciation raises the local price of unhedged euro invoices.",
        "study-imports-margin": "Import costs can reduce cash margins at fixed selling prices.",
        "study-energy-inflation": "Fuel prices can pass through to inflation when fuel is marginal.",
        "study-credit-demand": "An increase in bank credit supply can support household demand.",
        "study-hedged-imports": "Existing currency hedges can defer an exchange shock on euro invoices.",
    }
    source_rows = {(s.source, s.revision, s.digest, s.locator): s.id for s in graph.sources}
    cases = (
        (
            "rate",
            "inflation",
            "How do interest rates affect inflation?",
            {"evidence-0", "evidence-1", "evidence-2", "evidence-3"},
        ),
        ("income-tax", "demand", "How does income tax affect demand?", {"study-fiscal-demand"}),
        (
            "dollar-quote",
            "cash-margin",
            "Does a weak dollar reduce cash margins?",
            {"study-fx-import", "study-imports-margin", "study-hedged-imports"},
        ),
        ("fuel-price", "inflation", "How can fuel prices affect inflation?", {"study-energy-inflation"}),
        ("credit-supply", "demand", "What does bank credit supply mean for demand?", {"study-credit-demand"}),
    )

    def terms(value: str) -> set[str]:
        return set(re.findall(r"[a-z]+", value.casefold()))

    admitted_terms = {source: terms(text) for source, text in documents.items() if source in reviewed}

    def lexical(question: str) -> set[str]:
        query = terms(question)
        # Plain term overlap. The corpus contains the same exact, admitted references as
        # the graph arm, with no mechanism metadata or edges in the lexical ranking.
        scored = sorted((-len(query & words), source) for source, words in admitted_terms.items())
        return {source for score, source in scored[:5] if score < 0}

    def graph_lookup(start: str, end: str) -> set[str]:
        report = tracer.trace(start, end, at=AT, reviewed=reviewed, conditions=conditions)
        hints = trace_evidence_hints(report)[:5]
        return {source_rows[hint["source_id"], hint["revision"], hint["sha256"], hint["locator"]] for hint in hints}

    per_case = []
    for start, end, question, expected in cases:
        ordinary, assisted = lexical(question), graph_lookup(start, end)
        per_case.append(
            {"question": question, "expected": sorted(expected), "lexical": sorted(ordinary), "graph": sorted(assisted)}
        )

    def score(arm: str) -> dict[str, int]:
        hits = sum(len(set(case[arm]) & set(case["expected"])) for case in per_case)
        return {
            "selected": sum(len(case[arm]) for case in per_case),
            "relevant": hits,
            "complete": sum(set(case["expected"]) <= set(case[arm]) for case in per_case),
            "counterevidence_retrieved": int("study-hedged-imports" in per_case[2][arm]),
        }

    statuses: dict[str, str] = {}
    for start, end, _, _ in cases:
        for path in tracer.trace(start, end, at=AT, reviewed=reviewed, conditions=conditions)["paths"]:
            for link in path["links"]:
                statuses[link["relationship"]] = link["status"]
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "graph_sha256": digest(graph.to_wire()),
        "relationships": len(graph.relationships),
        "status_counts": {
            status: sum(value == status for value in statuses.values()) for status in sorted(set(statuses.values()))
        },
        "expected": sum(len(case["expected"]) for case in per_case),
        "lexical": {
            **score("lexical"),
            **_timing(lambda: [lexical(question) for _, _, question, _ in cases], count),
        },
        "graph": {
            **score("graph"),
            **_timing(lambda: [graph_lookup(start, end) for start, end, _, _ in cases], count),
        },
        "cases": per_case,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--traversal", action="store_true", help="Compare target pruning at increasing graph sizes")
    parser.add_argument(
        "--comparison", action="store_true", help="Compare term overlap with graph evidence on matched questions"
    )
    parser.add_argument("--repeat", type=int, default=200)
    args = parser.parse_args()
    if args.repeat < 2:
        parser.error("use at least two repetitions")
    if args.traversal or args.comparison:
        output: dict[str, Any] = {"integration": "mock", "repeat": args.repeat}
        if args.traversal:
            output["traversal"] = traversal(args.repeat)
        if args.comparison:
            output["comparison"] = retrieval_comparison(args.repeat)
        print(json.dumps(output, indent=2))
    else:
        main()
