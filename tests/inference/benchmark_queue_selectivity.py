"""Compare queue claim selectivity and contention against the PR #314 query."""

from __future__ import annotations

import argparse
import json
import platform
import sqlite3
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from gefi_model.adapters.inference.capacity import history
from gefi_model.adapters.inference.capacity.coordinator import _QUEUE_PROFILE, Admission, Coordinator, WorkerClient, job
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, percentile

OTHER = "7" * 64
UNSUPPORTED = "6" * 64
WORKLOADS = {
    "sparse_single": (11, False),
    "half_multi": (2, True),
    "dense_single": (1, False),
    "dense_multi": (1, True),
}


class JoinedPending(Coordinator):
    """The profile query merged in PR #314, including for single-profile workers."""

    def _pending(self, worker: Record) -> sqlite3.Cursor:
        profiles = set(worker["profiles"]) if "inference" in worker["kinds"] else set()
        if "execution" in worker["kinds"]:
            profiles.add("")
        return self.db.execute(
            f"SELECT jobs.* FROM json_each(?) AS allowed CROSS JOIN jobs "  # noqa: S608
            f"WHERE jobs.state = 'queued' AND {_QUEUE_PROFILE} = allowed.value ORDER BY jobs.position",
            (json.dumps(sorted(profiles)),),
        )


def contention(make: type[Coordinator], finished: int, rounds: int) -> Record:
    """Competing connections claim together, hold overlapping leases, then terminate together."""
    with TemporaryDirectory() as folder:
        path = Path(folder, "queue.db")
        names = [f"w{i}" for i in range(4)]
        workers: dict[str, Record] = {
            name: {
                "key": history.KEY,
                "host_id": "host",
                "kinds": ["inference"],
                "profiles": [history.MODEL, OTHER],
                "slots": 1,
            }
            for name in names
        }
        workers["idle"] = {**workers[names[0]], "profiles": [UNSUPPORTED]}
        hosts = {"host": 64 << 30}
        admission = Admission(tenant_running=1)
        now = finished * 1_000 + 1
        queue = make(path, hosts=hosts, workers=workers, now_ms=lambda: now, admission=admission)
        try:
            history.fill(queue, finished)
            for i in range(16 * rounds):
                probe = job(
                    job_id=f"probe-{i}",
                    kind="inference",
                    input_digest=f"{i:064x}",
                    base_commit="a" * 40,
                    run_bytes=1 << 20,
                    weight_bytes=1 << 30,
                    profile_digest=UNSUPPORTED if i % 2 else OTHER if i % 4 else history.MODEL,
                )
                eligible_order = i // 2
                queue.submit(probe, tenant=f"t{eligible_order % 4}", project=f"p{eligible_order // 4 % 2}")
            cancelled_status = queue.cancel("probe-1")
            assert cancelled_status == "cancelled"
            prompts = Barrier(len(names), timeout=30)

            def worker(name: str) -> list[tuple[str, int, str]]:
                clock = now
                local = make(path, hosts=hosts, workers=workers, now_ms=lambda: clock, admission=admission)
                client = WorkerClient(name, history.KEY, local.handle, lambda: clock, "first")
                samples = []
                resident = None
                try:
                    client.call("register")
                    for turn in range(rounds):
                        clock += 100
                        prompts.wait()
                        start = time.perf_counter_ns()
                        lease = client.claim(resident)
                        elapsed = (time.perf_counter_ns() - start) // 1_000
                        assert lease is not None
                        picked = lease["manifest"]
                        resident = picked["profile_digest"]
                        assert resident in workers[name]["profiles"]
                        prompts.wait()
                        if name == names[0] and turn == 0:
                            stopped = local.cancel(picked["job_id"])
                            alive = client.heartbeat(lease)
                            assert stopped == "leased"
                            assert not alive
                        try:
                            result = client.complete(lease, "f" * 64)
                        except Refusal as error:
                            if name != names[0] or turn != 0 or error.reason != "job_cancelled":
                                raise
                            result = "cancelled"
                        samples.append((picked["job_id"], elapsed, result))
                    return samples
                except BaseException:
                    prompts.abort()
                    raise
                finally:
                    local.close()

            with ThreadPoolExecutor(max_workers=len(names)) as workers_pool:
                claims = list(workers_pool.map(worker, names))
            flat = [claim for worker_claims in claims for claim in worker_claims]
            assert len({name for name, _, _ in flat}) == len(flat), "duplicate lease"
            by_job = {}
            served: Counter[str] = Counter()
            for name, _, result in flat:
                row = queue.job(name)
                assert row is not None
                assert (row["state"], row["attempts"], row["fence"]) == (result, 1, 1)
                assert row["result_digest"] == ("f" * 64 if result == "done" else None)
                by_job[name] = row["tenant"]
                served[row["tenant"]] += 1
            for turn in zip(*claims, strict=True):
                assert len({by_job[name] for name, _, _ in turn}) == len(names), "running tenant cap exceeded"
            cancelled = queue.job("probe-1")
            assert cancelled is not None
            assert (cancelled["state"], cancelled["attempts"]) == ("cancelled", 0)
            assert queue.check() == []
            latencies = [elapsed for _, elapsed, _ in flat]
            return {
                "finished_jobs": finished,
                "workers": len(names),
                "rounds": rounds,
                "claim_p50_us": percentile(latencies, 500),
                "claim_p95_us": percentile(latencies, 950),
                "completed": sum(state == "done" for _, _, state in flat),
                "cancelled_while_leased": sum(state == "cancelled" for _, _, state in flat),
                "cancelled_while_waiting": 1,
                "claims_per_tenant": dict(sorted(served.items())),
            }
        finally:
            queue.close()


def matrix(histories: list[int], rounds: int) -> Record:
    paired = []
    for finished in histories:
        for workload, (stride, multiple) in WORKLOADS.items():
            arms = {}
            for arm, indexed in (("active_scan", Coordinator), ("pr314", JoinedPending), ("ordered", Coordinator)):
                with ProcessPoolExecutor(1) as pool:
                    arms[arm] = pool.submit(
                        history.measure,
                        finished,
                        False,
                        rounds,
                        mixed=True,
                        indexed=indexed,
                        scan_pending=arm == "active_scan",
                        eligible_every=stride,
                        multiple_profiles=multiple,
                    ).result()
            identities = {row["answers_digest"] for row in arms.values()}
            if len(identities) != 1 or any(row["damage"] for row in arms.values()):
                raise RuntimeError(f"queue outcomes differ for {finished} {workload}")
            paired.append({"workload": workload, "eligible_at_start": (499 // stride) + 1, "arms": arms})
    return {
        "schema": "gefi.model.queue-selectivity.v1",
        "integration": "mock",
        "host": f"{platform.system()} {platform.machine()}",
        "sqlite": sqlite3.sqlite_version,
        "rounds": rounds,
        "queued_at_start": 500,
        "pairs": paired,
        "contention": [
            {
                "active_scan": contention(history.ScanPending, size, rounds),
                "pr314": contention(JoinedPending, size, rounds),
                "ordered": contention(Coordinator, size, rounds),
            }
            for size in histories
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--histories", nargs="+", type=int, default=[1_000, 100_000])
    parser.add_argument("--rounds", type=int, default=40, choices=range(1, 46), metavar="1..45")
    args = parser.parse_args()
    print(json.dumps(matrix(args.histories, args.rounds), indent=2, allow_nan=False))
