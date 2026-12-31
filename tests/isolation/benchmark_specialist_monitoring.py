"""Measure the synthetic #273 operator drill without a live provider or a model."""

from __future__ import annotations

import json
import resource
import sys
import tempfile
from itertools import chain
from pathlib import Path
from statistics import median
from time import perf_counter

from isolation.monitoring_cases import WINDOW, Harness, batch, rows
from isolation.world import NOW


def drill(folder: Path) -> dict[str, object]:
    h = Harness.create(folder)
    monitor = h.monitor()
    timings = []
    output = []
    stored = alerts = false_alarms = 0
    receipt = ""
    for index, (wrong, shock, expected) in enumerate(
        (
            (0, False, "healthy"),
            (1000, False, "healthy"),
            (3000, False, "degraded"),
            (0, True, "degraded"),
            (0, False, "healthy"),
        )
    ):
        end = NOW + (index + 1) * WINDOW
        h.world.now = end
        start = perf_counter()
        written = batch(monitor, chain.from_iterable(rows(h.store.feed, index, count=10_000, wrong=wrong, shock=shock)))
        stored += written
        ingest = perf_counter() - start
        start = perf_counter()
        decision = monitor.evaluate(end)
        elapsed = perf_counter() - start
        timings.append(elapsed)
        alerts += decision.report.alert
        false_alarms += decision.report.verdict == "degraded" and expected == "healthy"
        receipt = decision.receipt_sha256
        output.append(
            {
                "window": index,
                "verdict": decision.report.verdict,
                "expected": expected,
                "proposal": decision.report.proposal,
                "alert": decision.report.alert,
                "receipt_sha256": receipt,
                "ingest_ms": round(1000 * ingest, 2),
                "decision_ms": round(1000 * elapsed, 2),
                "synthetic_seconds_to_detection": WINDOW - 1 if decision.report.verdict == "degraded" else None,
            }
        )
        assert decision.report.verdict == expected
    head = h.head()
    authority = h.world.ledger.audit_checkpoint()
    start = perf_counter()
    h.world.open()
    restarted = h.monitor(store=h.reopened(head), checkpoint=authority)
    reopen = perf_counter() - start
    start = perf_counter()
    same = restarted.evaluate(NOW + 5 * WINDOW)
    recovery = perf_counter() - start
    assert same.receipt_sha256 == receipt
    assert not same.newly_recorded
    assert h.head() == head
    assert stored == 100_000
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "observations": stored,
        "forecast_observations": 50_000,
        "outcome_observations": 50_000,
        "windows": output,
        "median_decision_ms": round(1000 * median(timings), 2),
        "false_alarms": false_alarms,
        "alerts": alerts,
        "verified_reopen_ms": round(1000 * reopen, 2),
        "replay_ms": round(1000 * recovery, 2),
        "process_peak_rss_mib": round(rss / (1024**2 if sys.platform == "darwin" else 1024), 2),
        "database_mib": round(h.store.path.stat().st_size / 1024**2, 2),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gefi-shadow-monitor-") as directory:
        print(json.dumps(drill(Path(directory)), indent=2))
