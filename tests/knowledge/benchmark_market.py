"""Measure market replay with invented data and fresh SQLite connections.

Run per size with: uv run python tests/knowledge/benchmark_market.py 1000
Use --source-clocks to include an explicit event close and provider delay on every row.
The optional directory is created privately and must be outside any Git checkout.
"""

from __future__ import annotations

import argparse
import json
import math
import resource
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import date, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))

from knowledge.market_cases import ACCESS, MarketDesk, ask, quote, series

from gefi_model.knowledge.datasets import DatasetStore
from gefi_model.knowledge.market_records import MarketCalendar, MarketRecord, MarketSeries

FIRST = date(1990, 1, 1)
ARRIVAL = "2026-03-01T22:00:00Z"
AVAILABILITY = "2026-03-06T22:00:00Z"
CORRECTION = "2026-03-11T22:00:00Z"
CLOCK = "2026-03-20T00:00:00Z"
CALENDAR = MarketCalendar(
    calendar_id="BENCH-UTC",
    revision="v1",
    timezone="UTC",
    weekdays=(0, 1, 2, 3, 4, 5, 6),
)


def day(offset: int) -> str:
    return (FIRST + timedelta(days=offset)).isoformat()


def descriptor(number: int) -> MarketSeries:
    return series(series_id=f"asset-{number}", instrument=f"synthetic-{number}", calendar=CALENDAR)


def with_source_clocks(record: MarketRecord, series: MarketSeries, available_at: str) -> MarketRecord:
    close = series.calendar.close(date.fromisoformat(record.effective_on))
    assert close is not None
    return record.model_copy(update={"event_at": close, "available_at": available_at})


def import_baseline(desk: MarketDesk, observations: int, *, source_clocks: bool) -> None:
    for position in range(0, observations, 5_000):
        batch, tape = divmod(position, 10_000)
        spec = descriptor(batch)
        tape_size = min(5_000, observations - position)
        values = (quote(spec, day(tape + index), f"{index}.{index % 100:02}") for index in range(tape_size))
        if source_clocks:
            values = (with_source_clocks(record, spec, AVAILABILITY) for record in values)
        desk.add(f"batch-{position}", spec, *values, at=ARRIVAL)


def revise(desk: MarketDesk, *, source_clocks: bool) -> None:
    spec = descriptor(0)
    record = quote(spec, day(18), "225.04", vintage="second", revision=2, published="2026-03-11T21:00:00Z")
    if source_clocks:
        record = with_source_clocks(record, spec, CORRECTION)
    desk.add("revision-18", spec, record, at=CORRECTION)
    desk.clock.now = CLOCK


def p95_ms(elapsed: list[float]) -> float:
    return round(sorted(elapsed)[math.ceil(len(elapsed) * 0.95) - 1] * 1_000, 3)


def measure(size: int, root: Path, *, source_clocks: bool = False) -> dict[str, Any]:
    path = root / "incremental.db"
    desk = MarketDesk(path)
    started = time.perf_counter()
    import_baseline(desk, size, source_clocks=source_clocks)
    initial = time.perf_counter() - started
    desk.clock.now = CLOCK
    scoped = ask(start=day(10), end=day(29), cutoff="2026-03-07T21:00:00Z")
    before = desk.market.select(ACCESS, "asset-0", scoped)
    assert len(before.records) == 20

    started = time.perf_counter()
    revise(desk, source_clocks=source_clocks)
    update = time.perf_counter() - started
    assert desk.market.open(ACCESS, before.receipt) == before
    latest = scoped.model_copy(update={"mode": "latest", "role": "target"})
    current = desk.market.select(ACCESS, "asset-0", latest)
    assert current.receipt.data_sha256 != before.receipt.data_sha256

    rebuilt = MarketDesk(root / "rebuilt.db")
    started = time.perf_counter()
    import_baseline(rebuilt, size, source_clocks=source_clocks)
    revise(rebuilt, source_clocks=source_clocks)
    rebuild = time.perf_counter() - started
    assert rebuilt.market.select(ACCESS, "asset-0", latest) == current
    assert rebuilt.market.select(ACCESS, "asset-0", scoped) == before
    rebuilt.data.close()
    rebuilt.research.close()

    cold, warm = [], []
    for _ in range(30):
        started = time.perf_counter()
        with DatasetStore(path, desk.research) as connection:
            connection.market.select(ACCESS, "asset-0", latest)
        cold.append(time.perf_counter() - started)
        started = time.perf_counter()
        desk.market.select(ACCESS, "asset-0", latest)
        warm.append(time.perf_counter() - started)

    statements: list[str] = []
    steps = 0

    def advance() -> int:
        nonlocal steps
        steps += 1
        return 0

    desk.data.db.set_trace_callback(statements.append)
    desk.data.db.set_progress_handler(advance, 1)
    desk.market.select(ACCESS, "asset-0", latest)
    desk.data.db.set_progress_handler(None, 0)
    desk.data.db.set_trace_callback(None)
    query = next(sql for sql in statements if sql.startswith("\nSELECT e.day"))
    candidate_rows = desk.data.db.execute("SELECT COUNT(*) FROM (" + query + ")").fetchone()[0]  # noqa: S608
    tracemalloc.start()
    desk.market.select(ACCESS, "asset-0", latest)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    result = {
        "integration": "mock",
        "source_clocks": source_clocks,
        "original_observations": size,
        "incremental_observations": 1,
        "full_initial_ms": round(initial * 1_000, 2),
        "incremental_ms": round(update * 1_000, 2),
        "full_replay_ms": round(rebuild * 1_000, 2),
        "cold_p95_ms": p95_ms(cold),
        "cold_median_ms": round(statistics.median(cold) * 1_000, 3),
        "warm_p95_ms": p95_ms(warm),
        "warm_median_ms": round(statistics.median(warm) * 1_000, 3),
        "sample_count": len(warm),
        "market_sql_statements_per_warm_read": len(statements),
        "market_sql_vm_steps_per_warm_read": steps,
        "candidate_rows": candidate_rows,
        "records_returned": len(current.records),
        "warm_read_python_peak_bytes": peak,
        "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "dataset_db_bytes": path.stat().st_size,
        "same_full_and_incremental_windows": True,
    }
    desk.data.close()
    desk.research.close()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int, choices=(1_000, 100_000))
    parser.add_argument("--parent", type=Path)
    parser.add_argument("--source-clocks", action="store_true", help="Include event and provider availability clocks")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="market-replay-", dir=args.parent) as directory:
        print(json.dumps(measure(args.size, Path(directory), source_clocks=args.source_clocks), sort_keys=True))
