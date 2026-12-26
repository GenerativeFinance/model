from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest
from inference.support import GIB, sha

from gefi_model.adapters.inference.capacity import compare, simulate
from gefi_model.adapters.inference.capacity.coordinator import Coordinator, WorkerClient, job
from gefi_model.adapters.inference.capacity.placement import MAX_WAIT_MS, choose
from gefi_model.adapters.inference.profiling.canon import Refusal, digest

SMALL, LARGE = sha("small"), sha("large")
KEY = {name: sha(name).encode() for name in ("w1", "w2", "tests")}


def inference(name: Any, profile: Any = SMALL, weight: Any = 6 * GIB, **changes: Any) -> Any:
    return job(
        **{
            "job_id": name,
            "kind": "inference",
            "input_digest": sha(name),
            "base_commit": "a" * 40,
            "run_bytes": 2 * GIB,
            "profile_digest": profile,
            "weight_bytes": weight,
            **changes,
        }
    )


def execution(name: Any, **changes: Any) -> Any:
    return job(
        **{
            "job_id": name,
            "kind": "execution",
            "input_digest": sha(name),
            "base_commit": "a" * 40,
            "run_bytes": 4 * GIB,
            **changes,
        }
    )


class Rig(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 0
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.build()

    def build(self, hosts: Any = None, folder: Any = None, **changes: Any) -> None:
        workers = {
            name: {
                "key": KEY[name],
                "host_id": host,
                "kinds": kinds,
                "slots": slots,
                "profiles": [SMALL, LARGE] if "inference" in kinds else [],
            }
            for name, host, kinds, slots in (
                ("w1", "a", ["inference", "execution"], 2),
                ("w2", "b", ["inference"], 1),
                ("tests", "a", ["execution"], 1),
            )
        }
        self.queue = Coordinator(
            str(Path(folder or self.folder.name, "queue.db")),
            hosts=hosts or {"a": 24 * GIB, "b": 24 * GIB},
            workers=workers,
            now_ms=lambda: self.now,
            **changes,
        )
        self.addCleanup(self.queue.close)

    def worker(self, name: Any = "w1", instance: Any = "i1", seq: Any = 1, send: Any = None) -> Any:
        client = WorkerClient(name, KEY[name], send or self.queue.handle, lambda: self.now, instance, seq)
        client.call("register")
        return client

    def stored(self, job_id: str) -> dict[str, Any]:
        found = self.queue.job(job_id)
        assert found is not None
        return found

    def refused(self, reason: Any) -> Any:
        return pytest.raises(Refusal, match=f"^{reason}")


class Leases(Rig):
    def test_normal_run_and_duplicate_completion(self) -> None:
        assert self.queue.submit(inference("j1")) == "queued"
        assert self.queue.submit(inference("j1")) == "known"
        with self.refused("job_id_reused"):
            self.queue.submit(inference("j1", LARGE))
        worker = self.worker()
        lease = worker.claim()
        assert lease["load"] == "cold"
        assert worker.complete(lease, sha("r")) == "done"
        assert worker.complete(lease, sha("r")) == "already_done"
        with self.refused("completion_conflict"):
            worker.complete(lease, sha("other"))
        assert len(self.queue.events("done")) == 1
        assert self.stored("j1")["result_digest"] == sha("r")

    def test_failed_worker_loses_its_lease_before_rescheduling(self) -> None:
        self.queue.submit(inference("j1"))
        first, second = self.worker(), self.worker("w2")
        lease = first.claim()
        self.now = 59_999
        assert second.claim() is None
        self.now = 60_000
        with self.refused("lease_expired_locally"):  # the worker stops itself no later than the coordinator lets go
            first.complete(lease, sha("r"))
        moved = second.claim()
        assert (moved["manifest"]["job_id"], moved["fence"]) == ("j1", 2)
        lease["stop_at_ms"] = 10**9  # a worker that ignores its own deadline is still fenced
        with self.refused("lease_lost"):
            first.complete(lease, sha("r"))
        assert not first.heartbeat(lease)
        assert second.complete(moved, sha("r")) == "done"
        assert [e["kind"] for e in self.queue.events()].count("late_completion") == 1

    def test_worker_counts_the_lease_from_sending(self) -> None:
        self.queue.submit(inference("j1"))

        def slow(raw: Any) -> Any:
            self.now += 5000
            reply = self.queue.handle(raw)
            self.now += 5000
            return reply

        lease = self.worker(send=slow).claim()
        assert lease["stop_at_ms"] < self.stored("j1")["expires_ms"]

    def test_heartbeat_extends_until_the_timeout(self) -> None:
        self.queue.submit(inference("j1", timeout_ms=100_000))
        worker = self.worker()
        lease = worker.claim()
        self.now = 50_000
        assert worker.heartbeat(lease)
        assert lease["stop_at_ms"] == 100000
        self.now = 100_000
        assert not worker.heartbeat(lease)
        assert self.stored("j1")["state"] == "queued"

    def test_network_loss_keeps_the_old_deadline(self) -> None:
        self.queue.submit(inference("j1"))
        worker = self.worker()
        lease = worker.claim()
        worker.send = lambda raw: None
        self.now = 30_000
        assert worker.heartbeat(lease)
        self.now = 60_000
        assert not worker.heartbeat(lease)

    def test_restarted_worker_does_not_inherit_its_lease(self) -> None:
        self.queue.submit(inference("j1"))
        old = self.worker()
        lease = old.claim()
        new = self.worker(instance="i2", seq=old.seq + 1)
        assert new.claim() is None
        old.seq = new.seq
        with self.refused("worker_instance_not_registered"):
            old.complete(lease, sha("r"))
        self.now = 60_000
        new.seq = old.seq
        assert new.claim()["fence"] == 2

    def test_attempts_are_bounded(self) -> None:
        self.queue.submit(inference("j1", max_attempts=2))
        worker = self.worker()
        for expected in ("queued", "failed"):
            assert worker.release(worker.claim(), "memory-pressure") == expected

    def test_cancellation(self) -> None:
        for name in ("j1", "j2", "j3"):
            self.queue.submit(inference(name))
        worker = self.worker()
        lease, other = worker.claim(), worker.claim(SMALL)
        assert self.queue.cancel("j3") == "cancelled"
        assert [self.queue.cancel("j1"), self.queue.cancel("j2")] == ["leased", "leased"]
        assert not worker.heartbeat(lease)
        assert worker.release(lease, "cancelled") == "cancelled"
        with self.refused("job_cancelled"):
            worker.complete(other, sha("r"))
        self.now = 120_000
        self.queue.expire()
        assert {row["state"] for row in self.queue.jobs()} == {"cancelled"}

    def test_queue_survives_a_coordinator_restart(self) -> None:
        self.queue.submit(inference("j1"))
        self.queue.submit(inference("j2"))
        worker = self.worker()
        lease = worker.claim()
        self.queue.close()
        self.build()
        worker.send = self.queue.handle
        assert worker.complete(lease, sha("r")) == "done"
        assert worker.claim(SMALL)["manifest"]["job_id"] == "j2"


class Messages(Rig):
    def test_forged_and_replayed_messages(self) -> None:
        sent = []

        def record(raw: Any) -> Any:
            sent.append(raw)
            return self.queue.handle(raw)

        self.queue.submit(inference("j1"))
        worker = self.worker(send=record)
        worker.claim()
        assert json.loads(self.queue.handle(sent[-1]))["body"]["reason"] == "message_replayed"
        forged = json.loads(sent[-1])
        forged["body"]["seq"] = 99
        assert json.loads(self.queue.handle(json.dumps(forged).encode()))["body"]["reason"] == "message_not_authentic"
        for raw in (
            b"",
            b"[]",
            b'{"body":{},"mac":""}',
            b'{"body":{"worker_id":[],"instance":"i","seq":1,"action":"x","data":{}},"mac":"\xc3\xa9"}',
            b"x" * 70_000,
        ):
            with self.subTest(raw[:20]):
                assert json.loads(self.queue.handle(raw))["mac"] is None

    def test_text_without_a_unicode_form_is_refused_by_name(self) -> None:
        body = {"worker_id": "w1", "instance": "i1", "seq": 1, "action": "register", "data": "\ud800"}
        for message in ({"body": body, "mac": "0" * 64}, {"body": {**body, "data": {}}, "mac": "\ud800"}):
            reply = json.loads(self.queue.handle(json.dumps(message).encode()))
            assert reply["body"]["status"] == "refused"
            assert reply["mac"] is None
        assert json.loads(self.queue.handle(b'{"body":' + b"9" * 5000 + b"}"))["body"]["reason"] == "json_malformed"
        with self.refused("reply_not_authentic"):
            WorkerClient("w1", KEY["w2"], self.queue.handle, lambda: 0, "i1", 50).call("register")

    def test_manifest_digest_must_match(self) -> None:
        self.queue.submit(inference("j1"))
        worker = self.worker()
        lease = worker.claim()
        with self.refused("manifest_digest_mismatch"):
            worker.call("complete", job_id="j1", fence=1, manifest_digest=sha("x"), result_digest=sha("r"))
        assert self.stored("j1")["state"] == "leased"
        assert worker.complete(lease, sha("r")) == "done"

    def test_scope_is_closed(self) -> None:
        for change in ({"effects": "merge"}, {"network": "any"}, {"extra": 1}):
            with self.subTest(change), pytest.raises(Refusal):
                self.queue.submit({**execution("j1"), **change})


class Admission(Rig):
    def test_hosts_do_not_pool_memory(self) -> None:
        with self.refused("job_fits_no_single_host"):
            self.queue.submit(inference("j1", LARGE, 30 * GIB))  # fits 48 GiB in total, but no single host

    def test_queue_limit_and_missing_worker(self) -> None:
        self.build(max_queue=1)
        with self.refused("no_worker_for_job"):
            self.queue.submit(inference("j3", sha("unapproved")))
        self.queue.submit(inference("j1"))
        with self.refused("queue_full"):
            self.queue.submit(inference("j2"))

    def test_neighbours_on_a_host_share_one_budget(self) -> None:
        for budget, fits in ((24 * GIB, True), (24 * GIB - 1, False)):  # 18 weights + 2 run + 4 tests
            with self.subTest(budget), tempfile.TemporaryDirectory() as folder:
                self.build(folder=folder, hosts={"a": budget, "b": GIB})
                self.queue.submit(inference("big", LARGE, 18 * GIB))
                infer, tests = self.worker(), self.worker("tests")
                assert infer.claim() is not None
                self.queue.submit(execution("t1"))
                assert (tests.claim() is not None) == fits

    def test_idle_model_counts_until_unloaded(self) -> None:
        self.build(hosts={"a": 21 * GIB, "b": 21 * GIB})
        self.queue.submit(inference("big", LARGE, 18 * GIB))
        infer, tests = self.worker(), self.worker("tests")
        infer.complete(infer.claim(), sha("r"))
        self.queue.submit(execution("t1"))
        assert tests.claim() is None
        assert infer.claim(LARGE)["load"] == "evict"

    def test_model_in_use_is_not_swapped(self) -> None:
        self.queue.submit(inference("j1"))
        self.queue.submit(inference("j2", LARGE, 12 * GIB))
        self.queue.submit(inference("j3"))
        worker = self.worker()
        first = worker.claim()
        with self.refused("resident_model_in_use"):
            worker.claim(None)
        with self.refused("resident_model_unknown"):
            worker.claim(LARGE)
        second = worker.claim(SMALL)
        assert (second["manifest"]["job_id"], second["load"]) == ("j3", "resident")
        with self.refused("worker_slots_full"):
            worker.claim(SMALL)
        worker.complete(first, sha("r"))
        assert worker.claim(SMALL) is None
        worker.complete(second, sha("r"))
        assert worker.claim(SMALL)["load"] == "swap"

    def test_pressure_refuses_new_work(self) -> None:
        self.queue.submit(inference("j1"))
        with self.refused("worker_memory_pressure"):
            self.worker().claim(None, "warn")
        assert self.stored("j1")["state"] == "queued"

    def pick(self, options: Any, now_ms: int, policy: str) -> Any:
        picked = choose(**options, now_ms=now_ms, policy=policy)
        return picked and picked[0]["job_id"]

    def test_locality_has_a_waiting_limit(self) -> None:
        queued = [
            {"manifest": inference("other", LARGE), "submitted_ms": 0},
            {"manifest": inference("same"), "submitted_ms": 1},
        ]
        options: Any = {
            "worker": {"kinds": ["inference"], "profiles": [SMALL, LARGE]},
            "resident": SMALL,
            "resident_bytes": 6 * GIB,
            "own": [],
            "free_bytes": 24 * GIB,
            "queued": queued,
        }
        assert self.pick(options, 10, "locality") == "same"
        assert self.pick(options, MAX_WAIT_MS, "locality") == "other"
        assert self.pick(options, 10, "fifo") == "other"


class Simulation(unittest.TestCase):
    def test_same_scenario_gives_the_same_record(self) -> None:
        raw = compare.build("single-sequential", seed=1, gap_ms=300_000, count=20)
        assert simulate.run(raw) == simulate.run(raw)

    def test_every_topology_survives_every_fault(self) -> None:
        for name, (_, workers, _) in compare.topologies().items():
            faults = [
                {"at_ms": 600_000 * (i + 1) + 1000 * j, "kind": kind, "worker_id": worker, "for_ms": 200_000}
                for i, kind in enumerate(simulate.FAULTS)
                for j, worker in enumerate(workers)
            ]
            with self.subTest(name):
                result = simulate.run(compare.build(name, seed=3, gap_ms=120_000, count=40, reviewers=4, faults=faults))
                assert result["tasks"]["finished"] == 40
                assert result["safety"] == {"overlapping_runs": 0, "double_completions": 0}
                assert result["recovery"]["requeued"] > 0
                assert result["recovery"]["digest_mismatches"] > 0
                assert result["recovery"]["duplicates_ignored"] > 0

    def test_slow_disk_makes_loading_slower(self) -> None:
        def end(faults: Any) -> Any:
            return simulate.run(
                compare.build("single-sequential", seed=2, gap_ms=600_000, count=10, reviewers=4, faults=faults)
            )["task_ms"]["p95"]

        assert end([{"at_ms": 0, "kind": "slow_disk", "worker_id": "w1", "for_ms": 10**8}]) > end([])

    def test_overlap_detector_detects(self) -> None:
        assert simulate._overlaps([("j", 1, "a", 0, 10), ("j", 2, "b", 9, 20)]) == 1
        assert simulate._overlaps([("j", 1, "a", 0, 10), ("j", 2, "b", 10, 20)]) == 0

    def test_simulation_never_recommends_hardware(self) -> None:
        result = simulate.run(compare.build("two-hosts-independent", seed=1, gap_ms=300_000, count=5))
        assert compare.decide([result]) == {"decision": "keep_single_host", "reason": "simulation_only"}
        assert digest(simulate.SCHEMA, {k: v for k, v in result.items() if k != "digest"}) == result["digest"]


if __name__ == "__main__":
    unittest.main()
