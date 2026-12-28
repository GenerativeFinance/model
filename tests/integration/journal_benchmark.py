"""How long a check of the controller's journal takes. Not a test.

Run `python tests/integration/journal_benchmark.py 10000`. Invented tasks with six events each go through the journal's own
transactions. Syncing to disk is off only while it fills.
"""

from __future__ import annotations

import json
import resource
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from gefi_model.canonical import digest
from gefi_model.controller import Journal

_CONTROLLER, _HUMAN = {"kind": "service", "id": "gefi-controller"}, {"kind": "human", "id": "operator"}
_STEPS = (
    ("submit", None, "received"), ("scope", "received", "scoped"), ("plan", "scoped", "planned"),
    ("authorize", "planned", "authorized"), ("used", "authorized", "authorized"), ("used", "authorized", "authorized"),
)  # fmt: skip
_USE = "UPDATE permits SET calls = calls + 1 WHERE task_id = ?"


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def _step(journal: Journal, task: str, number: int) -> None:
    event, source, target = _STEPS[number]
    with journal.transaction() as tx:
        document = tx.put(json.dumps({"task": task, "step": number, "text": "x" * 200}).encode())
        if number == 0:
            tx.sql.execute(
                "INSERT INTO tasks (task_id, state, attempt, repo, task_digest, expires_at, mock)"
                " VALUES (?, ?, 0, 'owner/name', ?, 9999999999, 1)",
                (task, target, document),
            )
        else:
            tx.sql.execute("UPDATE tasks SET state = ? WHERE task_id = ?", (target, task))
        if event == "authorize":
            tx.sql.execute("INSERT INTO permits (digest, task_id, kind) VALUES (?, ?, 'x')", (document, task))
        if event == "used":
            tx.sql.execute(_USE, (task,))
        actor = _HUMAN if event == "authorize" else _CONTROLLER
        tx.append(task, {
            "event": event, "from": source, "to": target, "attempt": 0, "actor": actor, "refs": [document],
            "failure": None, "idempotency_key": digest([task, number]),
        })  # fmt: skip


def _timed(call: Callable[[], object], times: int) -> list[float]:
    found = []
    for _ in range(times):
        start = time.perf_counter()
        call()
        found.append((time.perf_counter() - start) * 1000)
    return sorted(found)


def _use(journal: Journal) -> None:
    with journal.transaction() as tx:
        tx.sql.execute(_USE, ("task-0",))


def measure(events: int, folder: Path) -> dict[str, object]:
    path, clock = folder / "journal.sqlite3", _Clock()
    journal = Journal(path, clock)
    journal._connection.execute("PRAGMA synchronous = OFF")
    for number in range(events):
        _step(journal, f"task-{number // len(_STEPS)}", number % len(_STEPS))
    journal._connection.execute("PRAGMA synchronous = FULL")
    commits = _timed(lambda: _use(journal), 60)
    checks = _timed(journal.verify, max(3, min(20, 60_000 // events)))
    waits, failed, stop = [0.0], 0, threading.Event()

    def write() -> None:
        nonlocal failed
        other = Journal(path, clock)
        while not stop.is_set():
            try:
                waits.extend(_timed(lambda: _use(other), 1))
            except sqlite3.OperationalError:
                failed += 1
            time.sleep(0.002)
        other.close()

    writer = threading.Thread(target=write)
    writer.start()
    time.sleep(0.05)
    journal.verify()
    stop.set()
    writer.join()
    journal.close()
    return {
        "events": events, "check_runs": len(checks), "check_p50_ms": round(checks[len(checks) // 2], 1),
        "check_p95_ms": round(checks[int(len(checks) * 0.95)], 1),
        "commit_p95_ms": round(commits[int(len(commits) * 0.95)], 2), "longest_wait_ms": round(max(waits), 1),
        "failed_commits": failed, "file_mb": round(path.stat().st_size / 1e6, 1),
        "peak_memory_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
    }  # fmt: skip


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as place:
        print(json.dumps(measure(int(sys.argv[1]), Path(place))))
