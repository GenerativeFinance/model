"""Rehearse disabled availability and measure local catalogue projection from a clean wheel."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import gefi_model
from gefi_model.canonical import digest
from gefi_model.marketplace.portfolio import PortfolioRequest, SpecialistCatalogue, specialist_catalogue
from gefi_model.science.capabilities import CapabilityRequest, Target


def disabled(report: SpecialistCatalogue, expected: int) -> None:
    if (
        report.integration != "mock"
        or report.authorizes
        or report.authority_revision is not None
        or len(report.entries) != expected
        or any(row.status != "disabled" for entry in report.entries for row in entry.capabilities)
    ):
        raise RuntimeError("expected a complete, disabled fixture-only catalogue")


def benchmark(example: PortfolioRequest) -> list[dict[str, int | float]]:
    template = example.candidates[0]
    rows = []
    for count in (1, 100, 400):
        candidates = []
        for i in range(count):
            profile = template.specialist.model_copy(update={"model_id": f"fixture-{i:03d}"})
            candidates.append(CapabilityRequest(
                specialist=profile,
                targets=(Target(scope=template.targets[0].scope.model_copy(update={"specialist": profile})),),
            ))  # fmt: skip
        load = example.model_copy(update={"candidates": tuple(candidates)})
        times = []
        for _ in range(7):
            started = perf_counter_ns()
            report = specialist_catalogue(load, "2026-01-02T00:00:00Z")
            payload = report.model_dump_json()
            times.append((perf_counter_ns() - started) / 1_000_000)
            disabled(report, count)
        rows.append({"versions": count, "rows": count * 8, "samples": len(times),
                     "median_ms": round(median(times), 3), "response_bytes": len(payload)})  # fmt: skip
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("example", type=Path)
    parser.add_argument("--reverse", action="store_true")
    args = parser.parse_args()
    if not Path(gefi_model.__file__ or "").resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("install the wheel in a separate environment")
    request = PortfolioRequest.model_validate_json(args.example.read_bytes())
    if args.reverse:
        request = request.model_copy(update={"candidates": tuple(reversed(request.candidates))})
    started = perf_counter_ns()
    completed = subprocess.run(
        [str(args.cli.resolve()), "specialist-catalogue", "-"],
        input=request.model_dump_json(), capture_output=True, check=True, text=True, timeout=30
    )  # fmt: skip
    elapsed = round((perf_counter_ns() - started) / 1_000_000, 1)
    report = SpecialistCatalogue.model_validate_json(completed.stdout)
    disabled(report, len(request.candidates))
    print(json.dumps({
        "integration": "mock", "versions": len(report.entries), "cli_ms": elapsed,
        "disabled_rows": sum(len(entry.capabilities) for entry in report.entries),
        "catalogue_digest": digest(report.model_dump(mode="json", exclude={"asked_at"})),
        "projection_and_serialization": benchmark(request),
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()
