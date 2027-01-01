"""Reproduce the shadow deterioration, revision and rollback drill on public synthetic inputs."""

from __future__ import annotations

import argparse
import json
import math
import resource
import shutil
import sys
import tempfile
from collections.abc import Callable
from itertools import chain
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from isolation.monitoring_cases import WINDOW, Harness, batch, reliability_policy, source, temporal_rows
from isolation.world import NOW

from gefi_model.errors import GefiModelError
from gefi_model.ops.monitoring import Decision
from gefi_model.ops.monitoring_store import MonitorStore


def withheld(action: Callable[[], object], expected: str) -> str:
    try:
        action()
    except GefiModelError as error:
        if error.code == expected:
            return error.code
        raise
    raise AssertionError(f"expected {expected}")


def drill(folder: Path, size: int) -> dict[str, Any]:
    h = Harness.create(folder, policy=reliability_policy(expected=size, minority=size // 10), fallback=True)
    monitor = h.monitor()
    backup = folder / "first-window.sqlite3"
    stages = []
    timings = []
    receipts: dict[str, Decision] = {}
    forecasts = outcomes = 0

    def snapshot(name: str, end: int, expected: str, affected_at: int | None = None) -> Decision:
        started = perf_counter()
        decision = monitor.evaluate(end)
        elapsed = (perf_counter() - started) * 1000
        report = decision.report
        assert report.verdict == expected
        assert report.qualifies == "nothing"
        assert decision.newly_recorded
        timings.append(elapsed)
        receipts[name] = decision
        stages.append({
            "stage": name, "verdict": report.verdict, "expected": expected,
            "proposal": report.proposal, "alert": report.alert, "receipt_sha256": decision.receipt_sha256,
            "decision_ms": round(elapsed, 2),
            "seconds_to_detection": h.world.now - affected_at if affected_at is not None else None,
            "cohorts": tuple(item.model_dump(mode="json") for item in report.cohorts),
        })  # fmt: skip
        return decision

    scenarios = (
        "stable",
        "within_window_break",
        "minority_deterioration",
        "labels_delayed",
        "forecast_outage",
        "recovered",
    )
    for index, name in enumerate(scenarios):
        start = NOW + index * WINDOW
        end = start + WINDOW
        h.world.now = end
        count = size // 5 if name == "forecast_outage" else size
        data = temporal_rows(
            h.store.feed, index, count=count, minority=count // 10,
            structural_break=name == "within_window_break",
            minority_error=name == "minority_deterioration",
        )  # fmt: skip
        if name == "labels_delayed":
            pairs = tuple(data)
            assert batch(monitor, (row for row, _ in pairs)) == count
            forecasts += count
            delayed = snapshot(name, end, "degraded")
            assert delayed.report.cohorts[0].reliability is not None
            assert delayed.report.cohorts[0].reliability.status == "unknown"
            h.world.now += 3
            assert batch(monitor, (label for _, label in pairs)) == count
            outcomes += count
            snapshot("labels_arrived", end, "healthy")
            h.world.now += 1
            changed = source("economic-release-revision", at=h.world.now)
            assert batch(monitor, (
                label.model_copy(update={
                    "revision": 2, "released_at": h.world.now, "source": changed,
                    "observed": not label.observed,
                }) for _, label in pairs
            )) == count  # fmt: skip
            outcomes += count
            snapshot("outcomes_revised", end, "degraded", h.world.now)
        else:
            assert batch(monitor, chain.from_iterable(data)) == 2 * count
            forecasts += count
            outcomes += count
            expected = "healthy" if name in ("stable", "recovered") else "degraded"
            affected = (
                None if expected == "healthy" else start + (WINDOW // 2 + 1 if name == "within_window_break" else 1)
            )
            snapshot(name, end, expected, affected)
            if name == "stable":
                shutil.copyfile(h.store.path, backup)
                backup.chmod(0o600)

    recovery = receipts["recovered"]
    assert recovery.report.proposal == "independent_review_required"
    assert receipts["within_window_break"].report.proposal == "verified_simpler_route"
    assert {name for name, decision in receipts.items() if decision.report.alert} == {
        "within_window_break",
        "forecast_outage",
    }
    head = h.head()
    authority = h.world.ledger.audit_checkpoint()
    started = perf_counter()
    h.world.open()
    restarted = h.monitor(store=h.reopened(head), checkpoint=authority)
    reopen_ms = round((perf_counter() - started) * 1000, 2)
    started = perf_counter()
    replay = restarted.evaluate(NOW + len(scenarios) * WINDOW)
    replay_ms = round((perf_counter() - started) * 1000, 2)
    assert replay.receipt_sha256 == recovery.receipt_sha256
    assert not replay.newly_recorded
    assert h.head() == head

    last_end = NOW + len(scenarios) * WINDOW
    removed = source(f"features-{len(scenarios) - 1}")
    denied = h.monitor(store=h.reopened(head), allowed=lambda candidate: candidate != removed)
    source_status = withheld(lambda: denied.evaluate(last_end), "research_use_denied")
    h.world.now -= 1
    clock_status = withheld(lambda: restarted.evaluate(last_end), "clock_moved_backwards")
    h.world.now += 1
    restore_status = withheld(
        lambda: MonitorStore(backup, clock=lambda: h.world.now, feed=h.store.feed, expected_head=head), "head_missing"
    )
    assert h.head() == head
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "observations": forecasts + outcomes,
        "forecast_observations": forecasts,
        "outcome_observations": outcomes,
        "stages": stages,
        "decision_p50_ms": round(median(timings), 2),
        "decision_p95_ms": round(sorted(timings)[math.ceil(len(timings) * 0.95) - 1], 2),
        "false_alerts": sum(stage["alert"] and stage["expected"] == "healthy" for stage in stages),
        "healthy_stages": sum(stage["expected"] == "healthy" for stage in stages),
        "alerts": sum(stage["alert"] for stage in stages),
        "verified_reopen_ms": reopen_ms,
        "replay_ms": replay_ms,
        "replay_repeated_action": replay.newly_recorded,
        "withdrawal": source_status,
        "clock_rollback": clock_status,
        "older_restore": restore_status,
        "process_peak_rss_mib": round(rss / (1024**2 if sys.platform == "darwin" else 1024), 2),
        "database_mib": round(h.store.path.stat().st_size / 1024**2, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions-per-window", type=int, default=10_000)
    size = parser.parse_args().predictions_per_window
    if not 200 <= size <= 100_000 or size % 200:
        parser.error("use a multiple of 200 from 200 to 100,000")
    with tempfile.TemporaryDirectory(prefix="gefi-shadow-deterioration-") as directory:
        print(json.dumps(drill(Path(directory), size), indent=2))


if __name__ == "__main__":
    main()
