"""Exercise the installed capability CLI with invented inputs and no trusted authority."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from time import perf_counter_ns

import gefi_model
from gefi_model.canonical import digest
from gefi_model.contracts.receipts import Metric
from gefi_model.science.capabilities import (
    Assessment,
    Capability,
    CapabilityMatrix,
    CapabilityRequest,
    CapabilityScope,
    DataBinding,
    Measurements,
    SpecialistBinding,
    Target,
)

PRODUCT = "cc38353703a7134e98afc50ff41cb3a9e31203db"


@dataclass(frozen=True)
class Example:
    model: str
    capability: Capability
    question: str
    values: tuple[int, int] | None = None
    expected: Fraction | None = None
    missing: str | None = None


EXAMPLES = (
    Example("GF-M04", "structured_chart_reading", "maturity_spread_bps", (90, 70), Fraction(20)),
    Example("GF-M38", "deterministic_calculation", "runway_months", (900, 300), Fraction(3)),
    Example("GF-M01", "structured_chart_reading", "select_vintage_as_of", missing="no_admitted_source_evidence"),
    Example("GF-M53", "market_pattern_recognition", "false_breakout", missing="independent_pattern_labels_missing"),
    Example("GF-M55", "economic_reasoning", "compare_macro_methods", missing="comparable_methods_unresolved"),
    Example(
        "GF-M89", "visual_interpretation", "interpret_implied_volatility", missing="verified_surface_lineage_needed"
    ),
    Example(
        "GF-M64", "scenario_analysis", "option_volatility_stress", missing="failed_evidence_and_unresolved_conflicts"
    ),
)


def input_for(example: Example) -> CapabilityRequest:
    profile = SpecialistBinding(
        tenant="fixture-tenant", project="fixture-project", purpose="analysis", model_id=example.model,
        version="fixture-v1", configuration=digest([example.model, "invented"]), product_revision=PRODUCT,
    )  # fmt: skip
    scope = CapabilityScope(
        specialist=profile,
        capability=example.capability,
        market="fixture-market",
        horizon=None,
        question_type=example.question,
        data=(DataBinding(snapshot=digest([example.model, "fixture-data"]), rights=digest("fixture-only")),),
        features=digest("fixture-features"),
        benchmark=digest([example.question, "synthetic-v1"]),
    )
    blockers = ("owner_not_verified",)
    target = Target(scope=scope, blockers=(*blockers, example.missing) if example.missing else blockers)
    totals: tuple[Assessment, ...] = ()
    if example.values is not None:
        first, second = example.values
        begin = perf_counter_ns()
        result = Fraction(first, second) if example.question == "runway_months" else Fraction(first - second)
        elapsed = (perf_counter_ns() - begin + 999_999) // 1_000_000
        totals = (Assessment(scope=scope, measurements=Measurements(
            safe_coverage=Metric(name="safe_coverage", numerator=1, denominator=1),
            numeric_errors=Metric(name="numeric_errors", numerator=int(result != example.expected), denominator=1),
            total_cost_microusd=0, cost_cases=1, latency_ms_p95=elapsed, latency_cases=1,
        ), limitations=("synthetic_scalar_case",)),)  # fmt: skip
    return CapabilityRequest(specialist=profile, targets=(target,), assessments=totals)


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("cli", type=Path)
    args.add_argument("--reverse", action="store_true")
    options = args.parse_args()
    if not Path(gefi_model.__file__ or "").resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("install the wheel in a separate environment before running the rehearsal")
    outputs = {}
    normalized = {}
    timings = []
    for example in reversed(EXAMPLES) if options.reverse else EXAMPLES:
        asked = input_for(example)
        started = perf_counter_ns()
        completed = subprocess.run(
            [str(options.cli.resolve()), "science", "capability-matrix", "-"],
            input=asked.model_dump_json(),
            capture_output=True,
            check=True,
            text=True,
            timeout=30,
        )
        timings.append(round((perf_counter_ns() - started) / 1_000_000, 1))
        report = CapabilityMatrix.model_validate_json(completed.stdout)
        if report.authorizes or any(row.status != "disabled" for row in report.rows):
            raise RuntimeError(f"synthetic evidence enabled {example.model}")
        row = next(item for item in report.rows if item.scope == asked.targets[0].scope.identity)
        if example.missing and example.missing not in row.blockers:
            raise RuntimeError(f"missing explanation for {example.model}")
        if row.measurements is not None and row.measurements.numeric_errors != Metric(
            name="numeric_errors", numerator=0, denominator=1
        ):
            raise RuntimeError(f"synthetic numeric counterexample for {example.model}")
        outputs[example.model] = report.to_wire()
        stable = report.model_dump(mode="json")
        del stable["asked_at"]
        for item in stable["rows"]:
            if item["measurements"] is not None:
                item["measurements"]["latency_ms_p95"] = None
                item["measurements"]["latency_cases"] = None
        normalized[example.model] = stable
    print(json.dumps({
        "integration": "mock", "product_revision": PRODUCT, "cases": len(EXAMPLES),
        "arms": {"deterministic": "two_synthetic_scalar_controls", "retrieval_assisted": "not_run", "ml": "not_run"},
        "stable_digest": digest(normalized), "cli_elapsed_ms": timings, "matrices": outputs,
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
