"""Paired SQLite deadline sweeps over the same synthetic durable queue."""

from __future__ import annotations

import argparse
import json
import platform
import resource
import sqlite3
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from gefi_model.adapters.inference.capacity.coordinator import Coordinator
from gefi_model.adapters.inference.capacity.health import Health
from gefi_model.adapters.inference.capacity.history import SIZES, fill
from gefi_model.adapters.inference.profiling.canon import Record, digest

DEADLINE_INDEXES = ("jobs_lease_due", "jobs_start_due", "jobs_retry_due")


def measure(queue: Coordinator, now: int, rounds: int) -> Record:
    def sweep() -> None:
        assert queue.expire() == 0
        assert queue.next_due_ms() == now + 1_000

    steps = 0

    def tick() -> int:
        nonlocal steps
        steps += 1
        return 0

    for _ in range(5):
        sweep()
    elapsed = []
    for _ in range(rounds):
        start = time.perf_counter_ns()
        sweep()
        elapsed.append(time.perf_counter_ns() - start)
    queue.db.set_progress_handler(tick, 1)
    try:
        sweep()
    finally:
        queue.db.set_progress_handler(None, 0)
    elapsed.sort()
    return {
        "sqlite_steps": steps,
        "p50_us": elapsed[rounds // 2] / 1000,
        "p95_us": elapsed[(rounds * 95 - 1) // 100] / 1000,
        "database_bytes": queue.db.execute("PRAGMA page_size").fetchone()[0]
        * queue.db.execute("PRAGMA page_count").fetchone()[0],
    }


def run(finished: int, active: int, rounds: int) -> Record:
    with TemporaryDirectory() as folder:
        path = Path(folder) / "queue.db"
        now = finished * 1_000
        health = Health()
        queue = Coordinator(path, hosts={}, workers={}, now_ms=lambda: now, health=health)
        try:
            fill(queue, finished + active)
            queue.db.execute(
                "UPDATE jobs SET state = 'queued', start_by_ms = CASE WHEN position % 2 = 0 THEN ? END "
                "WHERE position > ? AND position % 4 != 0",
                (now + 1_000, finished),
            )
            queue.db.execute(
                "UPDATE jobs SET state = 'leased', expires_ms = ? WHERE position > ? AND position % 4 = 0",
                (now + 2_000, finished),
            )
            queue.db.execute(
                "UPDATE jobs SET failed_ms = ? WHERE state = 'queued' AND position % 8 = 3",
                (now - health.elsewhere_ms + 1_500,),
            )
            queue.db.execute("VACUUM")
            current = measure(queue, now, rounds)
            for name in DEADLINE_INDEXES:
                queue.db.execute(f"DROP INDEX IF EXISTS {name}")
            queue.db.execute("VACUUM")
            scan = measure(queue, now, rounds)
            assert queue.check() == []
        finally:
            queue.close()
    return {"finished": finished, "active": active, "current": current, "scan": scan}


def burst(active: int) -> Record:
    """All queued jobs are overdue, with deadlines deliberately out of submission order."""

    def open_queue() -> Coordinator:
        return Coordinator(":memory:", hosts={}, workers={}, now_ms=lambda: active)

    pair: Record = {}
    seed = open_queue()
    try:
        fill(seed, active)
        seed.db.execute("UPDATE jobs SET state = 'queued', start_by_ms = ? - position % 100", (active,))
        for variant in ("scan", "indexed"):
            queue = open_queue()
            try:
                seed.db.backup(queue.db)
                if variant == "scan":
                    for name in DEADLINE_INDEXES:
                        queue.db.execute(f"DROP INDEX IF EXISTS {name}")
                steps = 0

                def tick() -> int:
                    nonlocal steps
                    steps += 100
                    return 0

                queue.db.set_progress_handler(tick, 100)
                try:
                    start = time.perf_counter_ns()
                    assert queue.expire() == active
                    elapsed = time.perf_counter_ns() - start
                finally:
                    queue.db.set_progress_handler(None, 0)
                assert queue.expire() == 0
                assert queue.next_due_ms() is None
                assert queue.check() == []
                pair[variant] = {
                    "sqlite_steps_rounded_down": steps,
                    "wall_us": elapsed / 1000,
                    "event_digest": digest("synthetic-expiry-burst.v1", queue.events()),
                }
            finally:
                queue.close()
    finally:
        seed.close()
    assert pair["scan"]["event_digest"] == pair["indexed"]["event_digest"]
    return {"active": active, **pair}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=100)
    parser.add_argument("--burst", action="store_true", help="measure a single burst with all start deadlines due")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    cases = [(count, 1_000) for count in SIZES] + [(SIZES[-1], 10_000)]
    results = (
        [burst(active) for active in (1_000, 10_000)]
        if args.burst
        else [run(finished, active, args.rounds) for finished, active in cases]
    )
    print(
        json.dumps(
            {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
                "rounds": 1 if args.burst else args.rounds,
                "process_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                * (1 if platform.system() == "Darwin" else 1024),
                "cases": results,
            },
            indent=2,
        )
    )
