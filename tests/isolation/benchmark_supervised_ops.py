"""Time two simulated supervisors and a restart after interrupted cleanup. No guest program runs on the host."""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from isolation.test_simulated import Lab

from gefi_model.runner.boundary import CleanupIncomplete

PAIRS = 25


def fail_cleanup(step: str, _: Path) -> None:
    if step == "machine stopped":
        raise PermissionError("synthetic cleanup interruption")


def measure(root: Path) -> dict[str, object]:
    sides = [root / name for name in ("left", "right")]
    for folder in sides:
        folder.mkdir()
    left, right = map(Lab, sides)
    serial, overlapping, cleanup = [], [], []
    try:
        with ThreadPoolExecutor(max_workers=1) as thread:
            for number in range(PAIRS):
                start = time.perf_counter()
                for lab in (left, right):
                    assert lab.run(f"serial-{number}").receipt["state"] == "exited"
                serial.append(time.perf_counter() - start)

                entered, released = threading.Event(), threading.Event()

                def hold(
                    step: str, _: Path, started: threading.Event = entered, done: threading.Event = released
                ) -> None:
                    if step == "guest started":
                        started.set()
                        if not done.wait(20):
                            raise TimeoutError("peer did not complete recovery")

                right.at = hold
                start = time.perf_counter()
                healthy = thread.submit(right.run, f"healthy-{number}")
                try:
                    assert entered.wait(10)
                    left.at = fail_cleanup
                    try:
                        left.run(f"interrupted-{number}")
                    except CleanupIncomplete:
                        [(run_id, _)] = left.bench.supervisor.journal.orphans()
                    else:
                        raise AssertionError("the interrupted run appeared to finish")
                    peer = right.host().machines()
                    assert len(peer) == 1
                    left.at = lambda *_: None
                    recovery = time.perf_counter()
                    assert left.bench.restart().recovered == [run_id]
                    cleanup.append(time.perf_counter() - recovery)
                    assert right.host().machines() == peer
                finally:
                    released.set()
                assert healthy.result(timeout=10).receipt["state"] == "exited"
                right.at = lambda *_: None
                overlapping.append(time.perf_counter() - start)
        retained = sum((side / "state" / "runs.sqlite3").stat().st_size for side in sides)
        assert all(not (lab.host().machines() or lab.bench.left_behind()) for lab in (left, right))
        return {
            "integration": "mock",
            "pairs": PAIRS,
            "serial_pair_median_ms": round(statistics.median(serial) * 1000, 1),
            "interrupted_pair_median_ms": round(statistics.median(overlapping) * 1000, 1),
            "restart_cleanup_median_ms": round(statistics.median(cleanup) * 1000, 1),
            "restart_cleanup_max_ms": round(max(cleanup) * 1000, 1),
            "retained_journal_bytes": retained,
            "remaining_machines_and_scratch": 0,
        }
    finally:
        for lab in (left, right):
            lab.bench.supervisor.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gefi-supervisor-benchmark-") as directory:
        sys.stdout.write(json.dumps(measure(Path(directory)), sort_keys=True) + "\n")
