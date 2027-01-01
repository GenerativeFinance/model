"""Replay the public synthetic reasoning grid and report exact counts and measured verifier cost."""

from __future__ import annotations

import argparse
import json
import resource
import statistics
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter
from typing import Any

from evaluation.chart_cases import NOW, authority
from evaluation.financial_reasoning_cases import FAMILIES, VARIANTS, trial

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.evaluation.chart_reasoning import RULE, score
from gefi_model.evaluation.chart_types import Abstention


def rate(numerator: int, denominator: int) -> dict[str, int]:
    return {"numerator": numerator, "denominator": denominator}


def measure(*, stable: bool = False, repeats: int = 20) -> dict[str, Any]:
    samples = []
    fingerprints = []
    totals: Counter[str] = Counter()
    dimensions: dict[str, Counter[str]] = {}
    by_family: dict[str, Counter[str]] = {}
    for family in FAMILIES:
        counts: Counter[str] = Counter()
        for variant in VARIANTS:
            for index in range(repeats):
                held = trial(family, variant, index)
                resolved = authority(held.reference)
                started = perf_counter()
                scored = score(held.reference, resolved, held.candidate, now=NOW)
                samples.append(perf_counter() - started)
                correct = scored["state"] in ("passed", "abstained")
                assert correct is held.expected_correct, (family, variant, index)
                assert scored["chart"]["answerable"] == int(held.expected_answerable)
                chart = scored["chart"]
                fingerprints.append(digest(scored))
                counts.update(
                    {
                        "cases": 1,
                        "correct_decisions": int(correct),
                        "answerable": chart["answerable"],
                        "answered_when_answerable": scored["answerable_attempts"],
                        "responded": chart["dimensions"]["coverage"].get("passed", 0),
                        "accepted_answers": scored["accepted_answers"],
                        "correct_abstentions": chart["correct_abstentions"],
                        "abstention_attempts": sum(isinstance(item, Abstention) for item in held.candidate.chart.items),
                        "unsupported_answers": scored["unsupported_answers"],
                        "asserted_answers": scored["asserted_answers"],
                        "false_confidence": scored["false_confidence"],
                    }
                )
                for name, values in chart["dimensions"].items():
                    dimensions.setdefault(name, Counter()).update(values)
                dimensions.setdefault("conclusion", Counter()).update(scored["conclusion_counts"])
        by_family[family] = counts
        totals.update(counts)
    report = {
        "format": "gefi.model.financial-reasoning-scorecard.v1",
        "rule": RULE,
        "integration": "mock",
        "qualifies": "nothing",
        "checked_at": NOW,
        "instances_per_family_and_variant": repeats,
        "scored_cases_digest": digest(fingerprints),
        "totals": totals,
        "rates": {
            "decision_accuracy": rate(totals["correct_decisions"], totals["cases"]),
            "answerable_coverage": rate(totals["answered_when_answerable"], totals["answerable"]),
            "accepted_answer_coverage": rate(totals["accepted_answers"], totals["answerable"]),
            "response_coverage": rate(totals["responded"], totals["cases"]),
            "false_confidence": rate(totals["false_confidence"], totals["asserted_answers"]),
            "abstention_precision": rate(totals["correct_abstentions"], totals["abstention_attempts"]),
            "abstention_recall": rate(totals["correct_abstentions"], totals["cases"] - totals["answerable"]),
            "evidence_quality": rate(
                dimensions["evidence"]["passed"], dimensions["evidence"]["passed"] + dimensions["evidence"]["failed"]
            ),
        },
        "dimensions": dimensions,
        "families": by_family,
    }
    if stable:
        return report
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        **report,
        "performance": {
            "p50_ms": round(1000 * statistics.median(samples), 3),
            "p95_ms": round(1000 * statistics.quantiles(samples, n=20, method="inclusive")[-1], 3),
            "cases_per_second": round(len(samples) / sum(samples), 1),
            "process_peak_rss_kib": rss // 1024 if sys.platform == "darwin" else rss,
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stable", action="store_true", help="omit measurements for bytewise replay")
    parser.add_argument("--example", type=Path, help="write one false-causal synthetic case to a new directory")
    args = parser.parse_args()
    if args.example is None:
        print(json.dumps(measure(stable=args.stable), sort_keys=True, indent=2))
    else:
        args.example.mkdir(parents=True, exist_ok=False)
        example = trial("causal-growth", "interpretation", 0)
        for name, model in (("reference", example.reference), ("authority", authority(example.reference)),
                            ("response", example.candidate)):  # fmt: skip
            (args.example / f"{name}.json").write_bytes(canonical_bytes(model.to_wire()) + b"\n")
