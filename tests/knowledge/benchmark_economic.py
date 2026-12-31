"""Measure exact synthetic account reconciliations and bounded policy tracing."""

from collections.abc import Callable
from statistics import median, quantiles
from time import perf_counter_ns

from knowledge.economy_cases import AT, economy, policy_path

from gefi_model.canonical import digest
from gefi_model.knowledge.economic_accounts import reconcile
from gefi_model.knowledge.economic_graph import Transmission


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


if __name__ == "__main__":
    main()
