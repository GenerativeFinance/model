"""Measure parse and join for a synthetic chart with the v1 maximum rows and series.

Run uv run python tests/integration/chart_benchmark.py. Timings exclude fixture construction and import.
"""

from __future__ import annotations

import json
import platform
import statistics
import time
import tracemalloc
from importlib import resources

from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.contracts.chart import MAX_ROWS, MAX_SERIES, ChartEvidence, ChartQuestion, ChartView
from gefi_model.contracts.chart_explanation import ChartExplanation
from gefi_model.contracts.common import Contract
from gefi_model.contracts.registry import ContractRegistry
from gefi_model.controller.chart import VerifiedChart, verify_chart

PARTS: tuple[type[Contract], ...] = (ChartView, ChartEvidence, ChartQuestion, ChartExplanation)


def workload() -> tuple[bytes, ...]:
    raw = resources.files("gefi_model.controller").joinpath("fixtures", "chart-gf-m04.json").read_bytes()
    bundle = strict_loads(raw)
    view = bundle["view"]
    series = view["series"][0]
    value = "1" * 93 + "/17"  # the 96-character number limit, no real financial value
    view["rows"] = [{"axis": str(row), "values": [value] * MAX_SERIES} for row in range(MAX_ROWS)]
    view["row_range"] = {"start": 0, "stop": MAX_ROWS}
    view["series"] = [{**series, "id": f"series-{column}"} for column in range(MAX_SERIES)]
    record = bundle["evidence"]["records"][0]
    record["cells"] = [
        {"row": row, "series": item["id"], "locator": f"rows/{row}/values/{column}"}
        for row in range(MAX_ROWS)
        for column, item in enumerate(view["series"])
    ]
    question = bundle["question"]
    question["rows"] = view["row_range"]
    question["series"] = [item["id"] for item in view["series"]]
    question["view"]["digest"] = bundle["evidence"]["view_digest"] = digest(view)
    reply = bundle["explanation"]
    reply["question_digest"] = digest(question)
    claim = reply["outcome"]["claims"][0]
    claim["support"][0]["cell"] = {"row": 0, "series": "series-0"}
    claim["quantity"]["value"] = value
    reply["outcome"]["claims"] = [claim]
    return tuple(canonical_bytes(bundle[name]) for name in ("view", "evidence", "question", "explanation"))


def main() -> None:
    raw = workload()
    registry = ContractRegistry(PARTS)
    view, evidence, question, explanation = (registry.parse(value) for value in raw)
    assert isinstance(view, ChartView)
    assert isinstance(evidence, ChartEvidence)
    assert isinstance(question, ChartQuestion)
    assert isinstance(explanation, ChartExplanation)
    trusted = VerifiedChart(view.scope, view.digest(), evidence.digest())

    def parse() -> None:
        for value in raw:
            registry.parse(value)

    def verify() -> None:
        verify_chart(question, view, evidence, explanation, verified=trusted, now=view.scope.as_of)

    measurements = {}
    for name, run in (("parse", parse), ("verify", verify)):
        samples = []
        for _ in range(25):
            start = time.perf_counter_ns()
            run()
            samples.append((time.perf_counter_ns() - start) / 1e6)
        tracemalloc.start()
        run()
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        measurements[name] = {
            "p50_ms": round(statistics.median(samples), 3),
            "p95_nearest_rank_ms": round(sorted(samples)[23], 3),
            "peak_traced_bytes": peak,
        }
    print(
        json.dumps(
            {
                "integration": "mock",
                "python": platform.python_version(),
                "rows": MAX_ROWS,
                "series": MAX_SERIES,
                "samples": 25,
                "max_document_bytes_observed": max(map(len, raw)),
                "total_bytes": sum(map(len, raw)),
                "wire_bytes": {part.CONTRACT: len(value) for part, value in zip(PARTS, raw, strict=True)},
                "measurements": measurements,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
