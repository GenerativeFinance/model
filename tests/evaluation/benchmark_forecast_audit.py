"""Measure the synthetic future audit. Run with `uv run python tests/evaluation/benchmark_forecast_audit.py`."""

import json
import statistics
import time
import tracemalloc

from gefi_model.evaluation.forecast import data, harness, methods, scenarios


def measure(quarters: int) -> dict[str, object]:
    study = {
        **scenarios.book()["studies"][0],
        "target_periods": [data.quarter(i) for i in range(16, 16 + quarters)],
    }
    rows = data.generate("linked", 7, quarters + 16)
    folds = harness._requests(study, rows)
    # Construct identical honest answers and folds before starting either measurement.
    honest = harness._in_order(methods.last_value, folds)
    times = []
    for _ in range(3):
        start = time.perf_counter()
        report = harness.audit(folds, rows, methods.last_value, honest)
        times.append(time.perf_counter() - start)
    tracemalloc.start()
    try:
        assert harness.audit(folds, rows, methods.last_value, honest) == report
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {
        "quarters": quarters,
        "folds": len(folds),
        "rows": len(rows),
        "median_ms": round(statistics.median(times) * 1000, 1),
        "peak_bytes": peak,
        "audit": report,
    }


if __name__ == "__main__":
    print(json.dumps([measure(n) for n in (24, 96, 192)], indent=2))
