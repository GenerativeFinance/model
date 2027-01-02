"""Reproduce the operational health and qualification hold on a synthetic 100k-observation feed."""

from __future__ import annotations

import argparse
import json
import resource
import sys
import tempfile
from itertools import chain
from pathlib import Path
from statistics import median
from time import perf_counter

from isolation.monitoring_cases import WINDOW, Harness, batch, operational_policy, reported_calls, rows, template
from isolation.world import NOW

from gefi_model.ops.monitoring_records import MonitorPolicy


def drill(folder: Path, size: int, *, legacy: bool) -> dict[str, object]:
    h = Harness.create(folder, policy=template() if legacy else operational_policy())
    available = True

    def checked(policy: MonitorPolicy, _now: int) -> bool:
        return available and policy.identity() == h.policy.identity()

    monitor = h.monitor(qualification_current=checked)
    receipts = []
    ingest_ms = []
    evaluate_ms = []
    rows_written = 0
    for window in range(5):
        end = NOW + (window + 1) * WINDOW
        h.world.now = end
        available = window != 3
        pairs = (
            rows(h.store.feed, window, count=size, shock=window == 1)
            if legacy
            else reported_calls(h.store.feed, window, count=size, damaged=window == 1)
        )
        started = perf_counter()
        rows_written += batch(monitor, chain.from_iterable(pairs))
        ingest_ms.append((perf_counter() - started) * 1000)
        started = perf_counter()
        result = monitor.evaluate(end)
        evaluate_ms.append((perf_counter() - started) * 1000)
        assert result.newly_recorded
        assert result.report.qualifies == "nothing"
        report = result.report
        degraded = window == 1 or (not legacy and window == 3)
        assert report.verdict == ("degraded" if degraded else "healthy")
        receipts.append({
            "receipt": result.receipt_sha256, "verdict": report.verdict, "proposal": report.proposal,
            "qualification": report.qualification, "alert": report.alert,
            "investigation": report.investigation.to_wire() if report.investigation is not None else None,
        })  # fmt: skip
    head = h.head()
    started = perf_counter()
    recovered = h.monitor(store=h.reopened(head), qualification_current=checked)
    reopen_ms = (perf_counter() - started) * 1000
    started = perf_counter()
    replay = recovered.evaluate(h.world.now)
    replay_ms = (perf_counter() - started) * 1000
    assert replay.receipt_sha256 == receipts[-1]["receipt"]
    assert not replay.newly_recorded
    assert replay.report.proposal == "independent_review_required"
    assert not replay.report.alert
    assert h.head() == head
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "arm": "legacy" if legacy else "operational",
        "observations": rows_written,
        "window_count": len(receipts),
        "ingest_ms_total": round(sum(ingest_ms), 2),
        "decision_ms_median": round(median(evaluate_ms), 2),
        "decision_ms_max": round(max(evaluate_ms), 2),
        "reopen_ms": round(reopen_ms, 2),
        "replay_ms": round(replay_ms, 2),
        "replay_repeated_alert": replay.newly_recorded and replay.report.alert,
        "false_alerts": sum(r["alert"] is True and r["verdict"] == "healthy" for r in receipts),
        "first_detection_fixture_seconds": WINDOW - 1,
        "database_bytes": h.store.path.stat().st_size,
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
        "decisions": receipts,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions-per-window", type=int, default=10_000)
    parser.add_argument("--legacy", action="store_true")
    args = parser.parse_args()
    if not 20 <= args.predictions_per_window <= 100_000:
        parser.error("--predictions-per-window must be between 20 and 100000")
    with tempfile.TemporaryDirectory(prefix="gefi-health-") as folder:
        print(json.dumps(drill(Path(folder), args.predictions_per_window, legacy=args.legacy), indent=2))


if __name__ == "__main__":
    main()
