"""Compare three economic retrieval modes on the same invented questions."""

from __future__ import annotations

import argparse
import json
import math
from statistics import median
from time import perf_counter_ns
from typing import Any

from repo.economic_cases import ALIASES, SCOPE, Owner, cases, source, world

from gefi_model.retrieval.economic import EconomicReport, EconomicRetriever, Mode
from gefi_model.retrieval.research import Library

BUDGET = 4_096
LIMIT = 5


def _ms(samples: list[int]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "p50": round(median(ordered) / 1e6, 3),
        "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1] / 1e6, 3),
    }


def comparison(padding: int, repeat: int, dense: int = 0) -> dict[str, Any]:
    library, metadata, owner = world(padding=padding)
    if dense:
        appendix = "".join(
            f"\n## Ledger note {j}\nInvented reconciliation detail for unrelated municipal assets." for j in range(24)
        )
        neighbors = tuple(
            source(f"dense-{i:04}", "Archive note with context." + appendix, stance="context") for i in range(dense)
        )
        revisions = (*library.revisions, *(row for row, _ in neighbors))
        metadata = (*metadata, *(passage for _, passage in neighbors))
        owner = Owner(list(revisions))
        library = Library(revisions, relations=library.relations, admission=owner)
    corpus = {(row.source_id, row.revision): row for row in library.revisions}
    questions = cases()

    def arm(mode: Mode) -> dict[str, Any]:
        results: list[EconomicReport] = []
        cold, warm, access = [], [], []
        brief_search = EconomicRetriever(library, metadata, aliases=ALIASES)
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
        completed = []
        counter_hits = alternative_hits = 0
        reciprocal, discounted = [], []
        outcome_hits = 0
        grounded_extracts = total_extracts = 0
        by_question = {}
        for case, report in zip(questions, results, strict=True):
            retrieved: set[str] = set()
            counters: set[str] = set()
            alternatives: set[str] = set()
            for row in report.evidence:
                pin = row.passage
                source = corpus[pin.source_id, pin.revision]
                literal = source.text.splitlines()[pin.line - 1]
                correct_locators += (
                    pin.sha256 == source.sha256
                    and pin.line in range(row.section_lines[0], row.section_lines[1] + 1)
                    and literal == row.quote
                    and source.workspace == SCOPE.workspace
                )
                retrieved.add(pin.source_id)
                if row.role == "counterevidence":
                    counters.add(pin.source_id)
                if row.role == "alternative":
                    alternatives.add(pin.source_id)
            hits += len(retrieved & case.relevant)
            counter_hits += len(counters & case.counterevidence)
            alternative_hits += len(alternatives & case.alternatives)
            if case.relevant and case.relevant <= retrieved:
                completed.append(case.name)
            by_question[case.name] = {
                "status": report.status, "reasons": report.reasons,
                "missing": sorted(case.relevant - retrieved),
                "unexpected": sorted(retrieved - case.relevant),
                "context_bytes": report.context_bytes,
            }  # fmt: skip
            refused = report.status == "abstained" or "causal_identification_unverified" in report.reasons
            if refused:
                absences.append(case.name)
            causal_unsupported += any(row.level == "verified_causal" for row in report.evidence) or (
                case.question.requires_causality and not refused
            )
            outcome_hits += refused == case.abstain
            if case.relevant:
                order = [row.passage.source_id for row in report.evidence]
                positive = [
                    i for i, name in enumerate(order, 1) if name in case.relevant and name not in order[: i - 1]
                ]
                reciprocal.append(1 / min(positive) if positive else 0)
                ideal = sum(1 / math.log2(i + 1) for i in range(1, min(LIMIT, len(case.relevant)) + 1))
                discounted.append(sum(1 / math.log2(i + 1) for i in positive) / ideal)
            if hasattr(brief_search, "brief"):
                brief = brief_search.brief(case.question, SCOPE, mode=mode, limit=LIMIT, context_byte_limit=BUDGET)
                for extract, item in zip(brief.cited_extracts, brief.report.evidence, strict=True):
                    p = item.passage
                    total_extracts += 1
                    grounded_extracts += (
                        json.dumps(corpus[p.source_id, p.revision].text.split("\n")[p.line - 1], ensure_ascii=False)
                        in extract
                        and f"[{p.source_id}@{p.revision}, line {p.line}, sha256 {p.sha256}]" in extract
                    )
        citations = sum(len(report.evidence) for report in results)
        return {
            "recall_at_5": {"retrieved": hits, "relevant": sum(len(case.relevant) for case in questions)},
            "mrr_at_5": round(sum(reciprocal) / len(reciprocal), 6),
            "ndcg_at_5": round(sum(discounted) / len(discounted), 6),
            "matching_abstention_outcomes": outcome_hits,
            "grounded_brief_extracts": (
                {"exact": grounded_extracts, "returned": total_extracts} if total_extracts else None
            ),
            "citation_accuracy": {"exact": correct_locators, "returned": citations},
            "citation_support": {"relevant": hits, "returned": citations},
            "evidence_completeness": {
                "complete": len(completed),
                "nonempty_judgments": sum(bool(c.relevant) for c in questions),
            },
            "counterevidence": {"retrieved": counter_hits, "required": sum(len(c.counterevidence) for c in questions)},
            "alternative_mechanisms": {
                "retrieved": alternative_hits,
                "required": sum(len(c.alternatives) for c in questions),
            },
            "unsupported_causal_claims": causal_unsupported,
            "causal_questions": sum(case.question.requires_causality for case in questions),
            "abstained": absences,
            "expected_abstentions": [case.name for case in questions if case.abstain],
            "questions": by_question,
            "latency_ms": {"cold": _ms(cold), "warm": _ms(warm)},
            "rights_reads": {"p50": median(access), "max": max(access)},
            "context_bytes": {
                "p50": median(r.context_bytes for r in results),
                "max": max(r.context_bytes for r in results),
            },
        }

    return {"sources": len(corpus), "arms": {"lexical": arm("lexical"), "entity": arm("entity"), "graph": arm("graph")}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--padding", type=int, nargs="+", default=[0, 5_000])
    parser.add_argument("--repeat", type=int, default=15)
    parser.add_argument("--dense", type=int, default=0, help="Additional documents in the inflation comparison")
    options = parser.parse_args()
    if options.repeat < 1 or options.dense < 0 or any(n < 0 for n in options.padding):
        parser.error("use positive repetitions and nonnegative corpus padding")
    print(json.dumps({
        "integration": "mock",
        "k": LIMIT,
        "context_byte_cap": BUDGET,
        "estimated_quote_token_cap_at_four_bytes_per_token": BUDGET // 4,
        "questions": len(cases()),
        "repetitions": options.repeat,
        "dense_padding": options.dense,
        "comparisons": [comparison(n, options.repeat, options.dense) for n in options.padding],
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
