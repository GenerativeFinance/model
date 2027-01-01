"""Does a long history make the queue slow? `gefi.model.queue-history.v1`.

    gefi-model inference queue-history --out experiments/capacity/queue-history.json

The same queue of waiting and running jobs is put behind 1,000, 10,000 and 100,000 finished ones. Then a caller asks for
an estimate and a worker claims, completes and claims again. `Plain` reads the whole history each time, as the queue did
before. It is the control here, and the tests compare both answer by answer. Times are measured on the machine that runs
this and are never the same twice. Counts are.
"""

from __future__ import annotations

import json
import platform
import resource
import sqlite3
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.capacity.coordinator import (
    _QUEUE_PROFILE,
    INDEXES,
    JOB_SCHEMA,
    KINDS,
    Coordinator,
    WorkerClient,
    job,
)
from gefi_model.adapters.inference.profiling.canon import Record, canonical, digest, seal

SCHEMA = "gefi.model.queue-history.v1"
SIZES = (1_000, 10_000, 100_000)
WAITING, TENANTS, PROJECTS, ROUNDS = 100, 4, 3, 40
KEY = b"synthetic-key-of-one-local-worker"
MODEL = "5" * 64


class ScanPending(Coordinator):
    """Indexed history with the previous full active-queue walk, for a paired local measurement."""

    def _index(self) -> None:
        for name, columns in INDEXES.items():
            if name != "jobs_waiting_profile":
                self.db.execute(f"CREATE INDEX IF NOT EXISTS {name} ON jobs {columns}")

    def _pending(self, worker: Record) -> sqlite3.Cursor:
        return self.db.execute("SELECT * FROM jobs WHERE state = 'queued' ORDER BY position")


class Plain(ScanPending):
    """Reads every job for each question and keeps no index. Slow, short and easy to check."""

    def _index(self) -> None:
        for name in INDEXES:
            self.db.execute(f"DROP INDEX IF EXISTS {name}")

    def _history(self, kind: str, last: int) -> tuple[list[int], int]:
        jobs = [row for row in self.db.execute("SELECT * FROM jobs") if json.loads(row["manifest"])["kind"] == kind]
        done = sorted((row for row in jobs if row["state"] == "done"), key=lambda row: row["finished_ms"])
        spent = sorted(row["finished_ms"] - row["started_ms"] for row in done[-last:])
        return spent, sum(row["state"] in ("queued", "leased") for row in jobs)

    def _served(self, places: set[tuple[str, str]]) -> tuple[dict[str, int], dict[tuple[str, str], int]]:
        within = {
            (row["tenant"], row["project"]): row["at"]
            for row in self.db.execute(
                "SELECT tenant, project, MAX(started_ms) AS at FROM jobs GROUP BY tenant, project"
            )
            if row["at"] is not None
        }
        tenants = {
            row["tenant"]: row["at"]
            for row in self.db.execute("SELECT tenant, MAX(started_ms) AS at FROM jobs GROUP BY tenant")
            if row["at"] is not None
        }
        return tenants, within


def _manifest(number: int) -> Record:
    model = number % 5 != 0
    return job(
        job_id=f"job-{number}",
        kind="inference" if model else "execution",
        input_digest=f"{number:064x}",
        base_commit="a" * 40,
        run_bytes=1 << 30,
        profile_digest=MODEL if model else None,
        weight_bytes=1 << 32 if model else 0,
    )


def fill(queue: Coordinator, finished: int) -> int:
    """Finished jobs, written straight into the table, one a second. Returns the time after the last."""

    def row(number: int) -> tuple[Any, ...]:
        manifest = _manifest(number)
        return (
            f"job-{number}",
            canonical(manifest).decode(),
            digest(JOB_SCHEMA, manifest),
            "done" if number % 20 else "failed",
            number * 1000,
            number * 1000 + 10,
            number * 1000 + 500 + number % 97,
            f"t{number % TENANTS}",
            f"p{number % PROJECTS}",
        )

    queue.db.execute("BEGIN IMMEDIATE")
    queue.db.executemany(
        "INSERT INTO jobs (job_id, manifest, digest, state, submitted_ms, started_ms, finished_ms, tenant, project, "
        "attempts, fence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1)",
        map(row, range(finished)),
    )
    queue.db.execute("COMMIT")
    return finished * 1000


class _Watched(sqlite3.Connection):
    """Measures how long each write lock was held."""

    held: list[int]
    begun = 0

    def execute(self, sql: str, *values: Any) -> sqlite3.Cursor:
        found = super().execute(sql, *values)
        if sql.startswith("BEGIN"):
            self.begun = time.perf_counter_ns()
        elif sql in ("COMMIT", "ROLLBACK"):
            self.held.append(time.perf_counter_ns() - self.begun)
        return found


def _spread(times: list[int]) -> Record:
    ordered = sorted(times)
    p50, p95 = (ordered[min(len(ordered) - 1, len(ordered) * share // 100)] // 1000 for share in (50, 95))
    return {"p50_us": p50, "p95_us": p95, "max_us": ordered[-1] // 1000}


def measure(
    finished: int,
    plain: bool,
    rounds: int = ROUNDS,
    *,
    mixed: bool = False,
    scan_pending: bool = False,
    indexed: type[Coordinator] = Coordinator,
    eligible_every: int = 11,
    multiple_profiles: bool = False,
) -> Record:
    """One process for one case, so that its peak memory is its own."""
    clock, decoded = [0], [0]
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "queue.db")
        make = Plain if plain else ScanPending if scan_pending else indexed
        worker = {"key": KEY, "host_id": "a", "kinds": list(KINDS), "slots": 2, "profiles": [MODEL]}
        workers = {"w1": worker}
        if mixed:
            eligible_profiles = [MODEL, "7" * 64] if multiple_profiles else [MODEL]
            workers = {
                "w1": {**worker, "kinds": ["inference"], "profiles": eligible_profiles},
                "unused": {**worker, "profiles": ["6" * 64]},
            }
        options: Any = {"hosts": {"a": 1 << 40}, "workers": workers, "now_ms": lambda: clock[0]}
        queue: Coordinator = Plain(path, **options)
        clock[0] = fill(queue, finished)
        for offset in range(500 if mixed else WAITING):
            number = finished + offset
            clock[0] += 1
            manifest = _manifest(number)
            if mixed:
                eligible = offset % eligible_every == 0
                execution = not eligible and offset % 5 == 4
                profile = eligible_profiles[offset // eligible_every % len(eligible_profiles)] if eligible else "6" * 64
                manifest = manifest | {
                    "kind": "execution" if execution else "inference",
                    "profile_digest": None if execution else profile,
                    "weight_bytes": 0 if execution else 1 << 32,
                }
            queue.submit(manifest, tenant=f"t{number % TENANTS}", project=f"p{number % PROJECTS}")
        queue.db.execute("VACUUM")
        queue.close()
        before = path.stat().st_size

        begun = time.perf_counter_ns()
        queue = make(path, **options)
        opened = (time.perf_counter_ns() - begun) // 1000
        added = path.stat().st_size - before
        queue.db.close()
        queue.db = sqlite3.connect(path, isolation_level=None, factory=_Watched)
        queue.db.row_factory = sqlite3.Row
        watched: Any = queue.db
        watched.held = []

        steps = [0]

        def step() -> int:
            steps[0] += 100
            return 0

        plainly = json.loads

        def loads(text: Any, **options: Any) -> Any:
            decoded[0] += '"schema":"' + JOB_SCHEMA in str(text)
            return plainly(text, **options)

        client = WorkerClient("w1", KEY, queue.handle, lambda: clock[0], "i1")
        client.call("register")
        cases: dict[str, list[int]] = {"outlook": [], "claim": []}
        locks: dict[str, list[int]] = {"outlook": [], "claim": []}
        answers: list[Any] = []

        def timed(name: str, call: Callable[[], Any]) -> Any:
            watched.held.clear()
            start = time.perf_counter_ns()
            found = call()
            cases[name].append(time.perf_counter_ns() - start)
            locks[name].append(max(watched.held))
            return found

        resident = None
        waits = []
        served: Counter[str] = Counter()
        begun = time.perf_counter_ns()
        for _ in range(rounds):
            clock[0] += 250
            answers.append(timed("outlook", lambda: queue.outlook("inference")))
            lease = timed("claim", partial(client.claim, resident))
            answers.append([lease["manifest"]["job_id"], lease["load"], lease["fence"]])
            row = queue.job(lease["manifest"]["job_id"])
            if row is None:
                raise RuntimeError("claimed job missing")
            waits.append(row["started_ms"] - row["submitted_ms"])
            served[row["tenant"]] += 1
            if lease["load"] != "none":
                resident = lease["manifest"]["profile_digest"]
            clock[0] += 250
            client.complete(lease, "f" * 64)
        run_ns = time.perf_counter_ns() - begun
        waits.sort()
        counts = {}
        statements: list[str] = []
        if mixed:
            queue.db.set_trace_callback(statements.append)
        queue.db.set_progress_handler(step, 100)
        setattr(json, "loads", loads)  # noqa: B010 - a type checker would refuse the assignment
        try:
            for name, call in (
                ("outlook", partial(queue.outlook, "inference")),
                ("claim", partial(client.claim, resident)),
            ):
                steps[0] = decoded[0] = 0
                call()
                counts[name] = {"database_steps": steps[0], "manifests_decoded": decoded[0]}
        finally:
            setattr(json, "loads", plainly)  # noqa: B010
            queue.db.set_trace_callback(None)
            queue.db.set_progress_handler(None, 0)
        pending = next(
            (
                sql
                for sql in statements
                if sql == "SELECT * FROM jobs WHERE state = 'queued' ORDER BY position"
                or (f"{_QUEUE_PROFILE} = " in sql and sql.endswith(("ORDER BY jobs.position", "ORDER BY position")))
            ),
            None,
        )
        query_plan = [] if pending is None else [row[3] for row in queue.db.execute("EXPLAIN QUERY PLAN " + pending)]
        damage = queue.check()
        queue.close()
    return {
        "finished_jobs": finished,
        "way": "whole_history" if plain else "active_scan" if scan_pending else "indexed",
        "outlook": {**_spread(cases["outlook"]), "lock": _spread(locks["outlook"]), **counts["outlook"]},
        "claim": {**_spread(cases["claim"]), "lock": _spread(locks["claim"]), **counts["claim"]},
        "queue_wait_p95_ms": waits[(rounds * 95 - 1) // 100],
        "jobs_per_second_milli": rounds * 10**12 // run_ns,
        "completed_attempts": rounds,
        "history_failed": (finished + 19) // 20,
        "service_fairness_milli": rounds**2 * 1000 // (TENANTS * sum(count**2 for count in served.values())),
        "open_us": opened,
        "file_bytes": before,
        "index_bytes": added,
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if platform.system() == "Darwin" else 1024),
        "answers_digest": digest(SCHEMA, {"answers": answers}),
        "damage": damage,
        **({"pending_query_plan": query_plan} if mixed else {}),
    }


def compare(sizes: tuple[int, ...] = SIZES, rounds: int = ROUNDS) -> Record:
    rows = []
    for size in sizes:  # one after the other, so that no case disturbs another
        for plain in (True, False):
            with ProcessPoolExecutor(1) as pool:
                rows.append(pool.submit(measure, size, plain, rounds).result())
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "measured",
            "integration": "mock",
            "machine": f"{platform.system()} {platform.machine()}",
            "sqlite": sqlite3.sqlite_version,
            "workload": {"waiting": WAITING, "tenants": TENANTS, "projects": PROJECTS, "rounds": rounds},
            "same_answers": all(
                a["answers_digest"] == b["answers_digest"] for a, b in zip(rows[::2], rows[1::2], strict=True)
            ),
            "rows": rows,
        }
    )
