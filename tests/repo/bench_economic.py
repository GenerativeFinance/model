"""Reproduce the paired #269 experiment without a model, private corpus, or network."""

from __future__ import annotations

import argparse
import json
import math
from statistics import median
from time import perf_counter_ns
from typing import Any, Literal

from repo.economic_cases import ALIASES, SCOPE, cases, world

from gefi_model.retrieval.economic import EconomicReport, EconomicRetriever

BUDGET = 4_096
LIMIT = 5


def _ms(samples: list[int]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "p50": round(median(ordered) / 1e6, 3),
        "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1] / 1e6, 3),
    }


def comparison(padding: int, repeat: int) -> dict[str, Any]:
    library, metadata, owner = world(padding=padding)
    corpus = {(row.source_id, row.revision): row for row in library.revisions}
    questions = cases()

    def arm(mode: Literal["lexical", "graph"]) -> dict[str, Any]:
        results: list[EconomicReport] = []
        cold, warm, access = [], [], []
        for iteration in range(repeat):
            for case in questions:
                started = perf_counter_ns()
                search = EconomicRetriever(library, metadata, aliases=ALIASES)
                first = search.retrieve(case.question, SCOPE, mode=mode, limit=LIMIT, context_byte_limit=BUDGET)
                cold.append(perf_counter_ns() - started)
                reads = owner.reads
                started = perf_counter_ns()
                result = search.retrieve(case.question, SCOPE, mode=mode, limit=LIMIT, context_byte_limit=BUDGET)
                warm.append(perf_counter_ns() - started)
                access.append(owner.reads - reads)
                assert first == result
                if iteration == 0:
                    results.append(result)
        hits = 0
        correct_locators = 0
        absences = []
        causal_unsupported = 0
        for case, report in zip(questions, results, strict=True):
            for row in report.evidence:
                pin = row.passage
                source = corpus[pin.source_id, pin.revision]
                literal = source.text.splitlines()[pin.line - 1]
                correct_locators += pin.sha256 == source.sha256 and literal == row.quote
                hits += pin.source_id in case.relevant
            refused = report.status == "abstained" or "causal_identification_unverified" in report.reasons
            if refused:
                absences.append(case.name)
            causal_unsupported += any(row.level == "verified_causal" for row in report.evidence) or (
                case.question.requires_causality and not refused
            )
        citations = sum(len(report.evidence) for report in results)
        return {
            "recall_at_5": {"retrieved": hits, "relevant": sum(len(case.relevant) for case in questions)},
            "citation_accuracy": {"exact": correct_locators, "returned": citations},
            "citation_support": {"relevant": hits, "returned": citations},
            "unsupported_causal_claims": causal_unsupported,
            "causal_questions": sum(case.question.requires_causality for case in questions),
            "abstained": absences,
            "expected_abstentions": [case.name for case in questions if case.abstain],
            "latency_ms": {"cold": _ms(cold), "warm": _ms(warm)},
            "rights_reads": {"p50": median(access), "max": max(access)},
            "context_bytes": {
                "p50": median(r.context_bytes for r in results),
                "max": max(r.context_bytes for r in results),
            },
        }

    return {"sources": len(corpus), "arms": {"lexical": arm("lexical"), "graph": arm("graph")}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--padding", type=int, nargs="+", default=[0, 5_000])
    parser.add_argument("--repeat", type=int, default=15)
    options = parser.parse_args()
    if options.repeat < 1 or any(n < 0 for n in options.padding):
        parser.error("use positive repetitions and nonnegative corpus padding")
    print(json.dumps({
        "integration": "mock",
        "k": LIMIT,
        "context_byte_cap": BUDGET,
        "estimated_quote_token_cap_at_four_bytes_per_token": BUDGET // 4,
        "questions": len(cases()),
        "repetitions": options.repeat,
        "comparisons": [comparison(n, options.repeat) for n in options.padding],
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
