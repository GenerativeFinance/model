from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from typing import Any, ClassVar

import pytest
from inference.support import GIB, sha

from gefi_model.adapters.inference.capacity import allocation, compare, fleet, reliability, simulate
from gefi_model.adapters.inference.capacity.compare import MODELS, RATES
from gefi_model.adapters.inference.capacity.coordinator import JOB_SCHEMA, Coordinator, WorkerClient, job
from gefi_model.adapters.inference.capacity.coordinator import Admission as Limits
from gefi_model.adapters.inference.capacity.health import Health
from gefi_model.adapters.inference.capacity.placement import MAX_WAIT_MS, choose
from gefi_model.adapters.inference.capacity.simulate import run
from gefi_model.adapters.inference.profiling.canon import Refusal, canonical, digest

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
    def test_priority_is_idempotent_and_stays_within_a_project_turn(self) -> None:
        self.queue.submit(inference("low"), tenant="a", project="one")
        self.queue.submit(inference("high"), tenant="a", project="one", priority=2)
        assert self.queue.submit(inference("high"), tenant="a", project="one", priority=2) == "known"
        with self.refused("job_id_reused"):
            self.queue.submit(inference("high"), tenant="a", project="one", priority=1)
        with self.refused("job_priority_invalid"):
            self.queue.submit(inference("bad"), priority=3)
        self.queue.submit(inference("other-project"), tenant="a", project="two")
        self.queue.submit(inference("other-tenant"), tenant="b", project="one")
        self.queue.submit(inference("cancelled"), tenant="b", project="one", priority=2)
        assert self.queue.cancel("cancelled") == "cancelled"
        worker = self.worker()
        resident = None
        for expected in ("high", "other-tenant", "other-project", "low"):
            self.now += 1
            lease = worker.claim(resident)
            assert lease is not None
            assert lease["manifest"]["job_id"] == expected
            assert "priority" not in lease["manifest"]
            resident = SMALL
            worker.complete(lease, sha("result"))

    def test_a_waiting_job_ages_past_priority_and_sets_the_wake_time(self) -> None:
        self.queue.submit(inference("expires"), start_within_ms=5, priority=2)
        self.queue.submit(inference("old"))
        assert self.queue.next_due_ms() == 5
        self.now = MAX_WAIT_MS
        self.queue.submit(inference("new"), priority=2)
        worker = self.worker()
        assert self.queue.next_due_ms() is None
        assert self.stored("expires")["state"] == "expired"
        lease = worker.claim()
        assert lease is not None
        assert lease["manifest"]["job_id"] == "old"

    def test_a_smaller_estimate_cannot_shrink_a_resident_model(self) -> None:
        self.build(hosts={"a": 11 * GIB, "b": 24 * GIB})
        worker = self.worker()
        self.queue.submit(inference("heavy", weight=8 * GIB))
        heavy = worker.claim()
        self.queue.submit(inference("light", weight=4 * GIB))
        assert worker.claim(SMALL) is None
        worker.complete(heavy, sha("result"))
        light = worker.claim(SMALL)
        assert light is not None
        assert light["load"] == "resident"

    def test_a_neighbour_cannot_spend_memory_still_booked_to_a_restarted_process(self) -> None:
        self.build(hosts={"a": 16 * GIB, "b": 24 * GIB}, policy="fifo")
        old = self.worker()
        self.queue.submit(inference("heavy", weight=8 * GIB))
        heavy = old.claim()
        self.queue.submit(inference("light", weight=4 * GIB))
        light = old.claim(SMALL)
        assert light is not None
        old.complete(heavy, sha("result"))
        self.queue.submit(execution("tests", run_bytes=7 * GIB))
        self.queue.submit(inference("replacement", weight=4 * GIB))
        new = self.worker(instance="i2", seq=old.seq + 1)
        assert new.claim() is None
        assert self.worker(name="tests").claim() is None
        self.now = 60_000
        next_lease = new.claim()
        assert next_lease is not None
        assert next_lease["load"] == "cold"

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
            "queued": [{**item, "tenant": "t"} for item in queued],
            "resident_tenant": "t",
            "own_tenants": set(),
            "turns": {"t": (0, -1)},
        }
        assert self.pick(options, 10, "locality") == "same"
        assert self.pick(options, MAX_WAIT_MS, "locality") == "other"
        assert self.pick(options, 10, "fifo") == "other"

    def test_overlapping_jobs_of_one_tenant_do_not_keep_another_out(self) -> None:
        options: Any = {
            "worker": {"kinds": ["inference"], "profiles": [SMALL]},
            "resident": SMALL,
            "resident_bytes": 6 * GIB,
            "own": [inference("a0")],
            "free_bytes": 24 * GIB,
            "queued": [
                {"manifest": inference("b0"), "submitted_ms": 0, "tenant": "b"},
                {"manifest": inference("a1"), "submitted_ms": 1, "tenant": "a"},
            ],
            "resident_tenant": "a",
            "own_tenants": {"a"},
            "turns": {"a": (1, 0), "b": (0, -1)},
        }
        assert self.pick(options, 10, "locality") == "a1"
        assert self.pick(options, MAX_WAIT_MS, "locality") is None  # the free slot waits until a0 has ended
        idle = {**options, "own": [], "own_tenants": set(), "turns": {"a": (0, 0), "b": (0, -1)}}
        assert self.pick(idle, MAX_WAIT_MS, "locality") == "b0"
        # A job that this worker could never run is no reason to stop.
        options["queued"][0]["manifest"] = inference("b0", LARGE)
        assert self.pick(options, MAX_WAIT_MS, "locality") == "a1"


class Backpressure(Rig):
    def test_the_queue_closes_at_the_high_mark_and_opens_at_the_low_one(self) -> None:
        self.build(admission=Limits(max_queue=10, high=4, low=2))
        for n in range(4):
            self.queue.submit(inference(f"j{n}"))
        with self.refused("queue_busy"):
            self.queue.submit(inference("j4"))
        assert self.queue.submit(inference("j0")) == "known"  # a repeated request is not new work
        assert self.queue.pressure() == {
            "open": False,
            "queued": 4,
            "running": 0,
            "tenants_waiting": 1,
            "oldest_wait_ms": 0,
        }
        self.queue.cancel("j0")
        with self.refused("queue_busy"):  # below the high mark is not enough
            self.queue.submit(inference("j4"))
        self.build(admission=Limits(max_queue=10, high=4, low=2))  # a restart does not open it
        assert not self.queue.pressure()["open"]
        self.queue.cancel("j1")
        assert self.queue.submit(inference("j4")) == "queued"
        kinds = [e["kind"] for e in self.queue.events() if e["kind"].startswith("admission")]
        assert kinds == ["admission_closed", "admission_opened"]

    def test_marks_must_make_sense(self) -> None:
        for reason, options in (
            ("queue_marks_incomplete", {"high": 3}),
            ("queue_low_mark_invalid", {"high": 3, "low": 3}),
            ("queue_high_mark_invalid", {"max_queue": 2, "high": 3, "low": 1}),
            ("tenant_queue_invalid", {"tenant_queue": 0}),
        ):
            with self.refused(reason):
                Limits(**options)

    def test_one_tenant_cannot_fill_the_queue(self) -> None:
        self.build(admission=Limits(tenant_queue=2))
        for name in ("a1", "a2"):
            self.queue.submit(inference(name), tenant="a")
        with self.refused("tenant_queue_full"):
            self.queue.submit(inference("a3"), tenant="a")
        self.queue.submit(inference("b1"), tenant="b")
        with self.refused("job_id_reused"):  # b cannot attach itself to a job of a
            self.queue.submit(inference("a1"), tenant="b")
        with self.refused("tenant_invalid"):
            self.queue.submit(inference("c1"), tenant="../a")

    def test_tenants_take_turns(self) -> None:
        for n in range(4):
            self.queue.submit(inference(f"a{n}"), tenant="a")
        self.queue.submit(inference("b0"), tenant="b")
        self.queue.submit(inference("b1"), tenant="b")
        worker, order, resident = self.worker(), [], None
        while lease := worker.claim(resident):
            self.now += 10
            order.append((lease["manifest"]["job_id"], lease["load"]))
            worker.complete(lease, sha("r"))
            resident = SMALL
        assert [name for name, _ in order] == ["a0", "b0", "a1", "b1", "a2", "a3"]
        # The model is loaded afresh whenever the tenant changes, and only then.
        assert [load for _, load in order] == ["cold", "clean", "clean", "clean", "clean", "resident"]

    def test_two_tenants_never_share_a_worker_at_the_same_time(self) -> None:
        self.queue.submit(inference("a0"), tenant="a")
        self.queue.submit(inference("b0"), tenant="b")
        self.queue.submit(execution("b1"), tenant="b")
        worker = self.worker()
        lease = worker.claim()
        assert worker.claim(SMALL) is None  # there is a free slot, but not for the other tenant
        assert self.worker("tests").claim()["manifest"]["job_id"] == "b1"  # another process may serve it
        worker.complete(lease, sha("r"))
        assert worker.claim(SMALL)["load"] == "clean"

    def test_a_tenant_has_a_limit_of_running_jobs(self) -> None:
        self.build(admission=Limits(tenant_running=1))
        for n in range(2):
            self.queue.submit(inference(f"a{n}"), tenant="a")
        first, second = self.worker(), self.worker("w2")
        assert first.claim() is not None
        assert second.claim() is None

    def test_a_job_that_nobody_started_in_time_expires(self) -> None:
        self.queue.submit(inference("late"), start_within_ms=1000)
        self.queue.submit(inference("patient"))
        self.queue.submit(inference("started"), start_within_ms=1000)
        self.now = 999
        worker = self.worker("w2")
        assert worker.claim()["manifest"]["job_id"] == "late"
        self.now = 1000
        assert self.stored("started")["state"] == "queued"
        assert self.queue.expire() == 1
        assert self.stored("started")["state"] == "expired"
        self.now = 999 + 60_000  # the worker is gone; a job that had started is not dropped but tried again
        self.queue.expire()
        assert {name: self.stored(name)["state"] for name in ("late", "patient")} == {
            "late": "queued",
            "patient": "queued",
        }

    def test_a_queue_file_of_the_earlier_version_still_opens(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            old = sqlite3.connect(Path(folder, "queue.db"))
            old.executescript("""
CREATE TABLE workers (worker_id TEXT PRIMARY KEY, instance TEXT NOT NULL, seq INTEGER NOT NULL, resident TEXT,
  resident_bytes INTEGER NOT NULL DEFAULT 0);
CREATE TABLE jobs (position INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT UNIQUE NOT NULL, manifest TEXT NOT NULL,
  digest TEXT NOT NULL, state TEXT NOT NULL, submitted_ms INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  fence INTEGER NOT NULL DEFAULT 0, worker_id TEXT, instance TEXT, started_ms INTEGER, expires_ms INTEGER,
  cancel INTEGER NOT NULL DEFAULT 0, result_digest TEXT, finished_ms INTEGER);
""")
            manifest = inference("j1")
            old.execute(
                "INSERT INTO jobs (job_id, manifest, digest, state, submitted_ms) VALUES ('j1', ?, ?, 'queued', 0)",
                (canonical(manifest).decode(), digest(JOB_SCHEMA, manifest)),
            )
            old.execute(
                "INSERT INTO workers VALUES ('w1', 'i0', 5, ?, ?)",
                (SMALL, 6 * GIB),
            )
            old.commit()
            old.close()
            self.build(folder=folder)
            assert self.queue.submit(manifest) == "known"
            client = WorkerClient("w1", KEY["w1"], self.queue.handle, lambda: self.now, "i0", 6)
            # Nobody knows whom the loaded model served, so it is loaded afresh.
            assert client.claim(SMALL)["load"] == "clean"  # type: ignore[index]


class Fleet(unittest.TestCase):
    def test_economics_counts_costs_of_attempts_that_were_never_accepted(self) -> None:
        runs = [
            {"tasks": {"accepted": 3}, "cost_microusd": {"hardware": 15, "energy": 3, "review": 72, "delay": 6}},
            {"tasks": {"accepted": 0}, "cost_microusd": {"hardware": 5, "energy": 1, "review": 10, "delay": 0}},
        ]
        assert fleet._economics(runs) == {
            "accepted_tasks": 3,
            "compute_microusd_per_accepted_task": 8,
            "total_microusd_per_accepted_task": 38,
        }
        assert fleet._economics(runs[1:]) == {
            "accepted_tasks": 0,
            "compute_microusd_per_accepted_task": None,
            "total_microusd_per_accepted_task": None,
        }

    def test_requests_on_one_host_slow_each_other_down_across_workers(self) -> None:
        done = {name: run(fleet.build(name, seed=1, count=20)) for name in ("one-48", "one-64-two-workers")}
        alone, shared = (done[n]["end_ms"] for n in ("one-48", "one-64-two-workers"))
        assert shared * 2 > alone  # two workers on one host are never two hosts
        hosts, workers, _ = fleet.configurations()["one-64-two-workers"]
        with pytest.raises(Refusal, match="batch_speed_missing"):
            simulate.scenario(name="x", hosts=hosts, workers=workers, models=MODELS, tasks=[], rates=RATES)

    def test_no_run_beats_the_bound(self) -> None:
        for name in fleet.configurations():
            if name != "four-24":
                raw = fleet.build(name, seed=2, count=20)
                assert run(raw)["end_ms"] >= fleet.least_ms(raw), name

    def test_four_small_hosts_cannot_run_a_large_model(self) -> None:
        with pytest.raises(Refusal, match="job_fits_no_single_host"):
            run(fleet.build("four-24", seed=1, count=20))

    def test_a_flood_of_one_tenant_does_not_starve_another(self) -> None:
        fair, plain = (run(fleet.flood(1, fair=on, count=30)) for on in (True, False))
        waits = [r["tenant_queue_p95_ms"]["small"] for r in (fair, plain)]
        assert waits[0] * 2 < waits[1]
        assert fair["loads"]["clean"] > 0 == plain["loads"]["clean"]

    def test_a_small_comparison_is_complete_and_repeats(self) -> None:
        first = fleet.compare(seeds=(1, 2), count=12, workers=2)
        assert first == fleet.compare(seeds=(1, 2), count=12, workers=2)
        assert first["evidence_class"] == "synthetic"
        assert first["decision"]["decision"] == "keep_single_host"
        assert first["configurations"]["four-24"]["status"] == "cannot_run"
        assert all(row.get("unsafe", 0) == 0 for row in first["configurations"].values())


class Condition(Rig):
    RULE = Health(failures=2, rest_ms=1000, most_ms=3000, elsewhere_ms=500)

    def break_down(self, worker: Any, reason: str = "runtime-failed") -> None:
        lease = worker.claim()
        assert lease is not None
        worker.release(lease, reason)

    def state(self, name: str = "w2") -> str:
        return str(self.queue.health()[name]["state"])

    def test_a_worker_that_keeps_failing_rests_longer_each_time(self) -> None:
        self.build(health=self.RULE)
        assert self.state() == "unseen"
        worker = self.worker("w2")
        for n in range(8):
            self.queue.submit(inference(f"a{n}", max_attempts=10))
        assert self.state() == "healthy"
        self.break_down(worker)
        assert self.state() == "failing"
        self.break_down(worker)
        assert self.state() == "resting"
        with self.refused("worker_resting"):
            worker.claim()
        with self.refused("worker_resting"):  # a new start does not end the rest
            self.worker("w2", "i2", 50).claim()
        assert self.queue.next_due_ms() == 500, "the failed job may come back first"
        self.now = 1000
        worker = self.worker("w2", "i3", 100)
        assert self.state() == "probation"
        self.break_down(worker)  # one failure is enough now, and the rest is twice as long
        self.now = 2999
        with self.refused("worker_resting"):
            worker.claim()
        self.now = 3000
        self.break_down(worker)
        self.now = 3000 + 3000  # the longest rest, not four times the first
        lease = worker.claim()
        worker.complete(lease, sha("r"))
        assert self.queue.health()["w2"] | {"silent_ms": 0} == {
            "state": "healthy",
            "failures": 0,
            "rests": 0,
            "silent_ms": 0,
            "running": 0,
        }

    def test_probation_means_one_job(self) -> None:
        self.build(health=Health(failures=1, rest_ms=1000, elsewhere_ms=0))
        worker = self.worker("w1")
        for n in range(3):
            self.queue.submit(inference(f"a{n}"))
        self.break_down(worker)
        self.now = 1000
        assert worker.claim() is not None
        with self.refused("worker_on_probation"):
            worker.claim(SMALL)

    def test_what_is_no_fault_of_the_worker_does_not_count(self) -> None:
        self.build(health=Health(failures=1))
        worker = self.worker("w2")
        for reason in ("memory-pressure", "shutdown", "cancelled"):
            self.queue.submit(inference(reason))
            self.break_down(worker, reason)
        self.queue.submit(inference("stopped"))
        lease = worker.claim()
        self.queue.cancel(lease["manifest"]["job_id"])
        worker.release(lease, "runtime-failed")
        assert self.state() == "healthy"

    def test_a_lost_lease_counts_as_a_failure(self) -> None:
        self.build(health=Health(failures=1))
        self.queue.submit(inference("a"))
        self.worker("w2").claim()
        self.now = 60_000
        self.queue.expire()
        assert self.state() == "resting"

    def test_a_failed_job_goes_to_another_worker_first(self) -> None:
        self.build(health=self.RULE)
        one, two = self.worker("w1"), self.worker("w2")
        self.queue.submit(inference("a"))
        self.break_down(one)
        assert one.claim() is None
        assert two.claim() is not None

    def test_a_failed_job_comes_back_when_nobody_else_can_take_it(self) -> None:
        self.build(health=self.RULE)
        one = self.worker("w1")
        self.queue.submit(inference("a"))
        self.break_down(one)
        assert one.claim() is not None, "the other worker was never seen"
        self.build(folder=tempfile.mkdtemp(dir=self.folder.name), health=self.RULE)
        one, _ = self.worker("w1"), self.worker("w2")
        self.queue.submit(inference("a"))
        self.break_down(one)
        self.now += 500
        assert one.claim() is not None, "the other worker did not take it in time"

    def test_what_failed_on_a_worker_is_the_last_that_it_tries_again(self) -> None:
        self.build(health=self.RULE)
        worker = self.worker("w1")
        self.queue.submit(inference("a"))
        self.queue.submit(inference("b"))
        self.break_down(worker)
        lease = worker.claim()
        assert lease["manifest"]["job_id"] == "b"

    def test_without_the_rule_nothing_changes(self) -> None:
        worker = self.worker("w2")
        self.queue.submit(inference("a", max_attempts=10))
        for _ in range(9):
            self.break_down(worker)
        assert self.state() == "healthy"

    def test_projects_of_one_tenant_take_turns(self) -> None:
        for n in range(4):
            self.queue.submit(inference(f"a{n}"), project="a")
        for n in range(2):
            self.queue.submit(inference(f"b{n}"), project="b")
        with self.refused("job_id_reused"):
            self.queue.submit(inference("a0"), project="b")
        worker, order, resident = self.worker("w2"), [], None
        while (lease := worker.claim(resident)) is not None:
            self.now += 1
            order.append(lease["manifest"]["job_id"])
            worker.complete(lease, sha("r"))
            resident = SMALL
        assert order == ["a0", "b0", "a1", "b1", "a2", "a3"]
        # One tenant owns both projects, so the model stays loaded.
        assert [event["detail"] for event in self.queue.events("leased")] == ["cold", *["resident"] * 5]

    def test_the_wait_is_estimated_only_from_enough_jobs(self) -> None:
        worker, resident = self.worker("w2"), None
        for n in range(5):
            assert self.queue.outlook("inference")["estimated_wait_ms"] is None
            self.queue.submit(inference(f"a{n}"))
            lease = worker.claim(resident)
            self.now += 1000
            worker.complete(lease, sha("r"))
            resident = SMALL
        assert self.queue.outlook("inference")["estimated_wait_ms"] == 0
        for n in range(3):
            self.queue.submit(inference(f"b{n}"))
        found = self.queue.outlook("inference")
        assert (found["slots"], found["jobs_ahead"], found["estimated_wait_ms"]) == (1, 3, 3000)
        assert self.queue.outlook("execution")["estimated_wait_ms"] is None
        with self.refused("job_kind_unknown"):
            self.queue.outlook("other")


class Broken(unittest.TestCase):
    def test_a_broken_worker_loses_tasks_without_the_rule_and_none_with_it(self) -> None:
        for name in reliability.NAMES:
            tasks = reliability.backlog(1, 30)
            fault = [{**reliability.BROKEN, "at_ms": 60_000}]
            plain, ruled = (run(reliability.build(name, tasks, health=rule, faults=fault)) for rule in (False, True))
            assert plain["tasks"]["finished"] < 30
            assert ruled["tasks"]["finished"] == 30, name
            assert ruled["recovery"]["worker_rests"] > 0
            assert ruled["safety"] == {"overlapping_runs": 0, "double_completions": 0}

    def test_every_topology_survives_every_fault_with_the_rule(self) -> None:
        for name, (_, workers, _) in compare.topologies().items():
            faults = [
                {"at_ms": 600_000 * (i + 1) + 1000 * j, "kind": kind, "worker_id": worker, "for_ms": 200_000}
                for i, kind in enumerate(simulate.FAULTS)
                for j, worker in enumerate(workers)
            ]
            raw = compare.build(name, seed=3, gap_ms=120_000, count=40, reviewers=4, faults=faults)
            result = run({**raw, "health": asdict(Health())})
            assert result["tasks"]["finished"] == 40, name
            assert result["safety"] == {"overlapping_runs": 0, "double_completions": 0}


class Allocation(unittest.TestCase):
    SHAPE: ClassVar[Any] = {
        "max_context_tokens": 32768,
        "cache": [{"kind": "kv", "layers": 10, "kv_heads": 4, "head_dim": 64}],
    }

    def test_more_slots_only_while_enough_jobs_fit(self) -> None:
        # 10 layers, 4 heads of 64, keys and values, 2 bytes each: 10,240 bytes for a token.
        options: Any = {"cache_budget_bytes": 10_240 * 16_384, "scratch_per_slot_bytes": 0}
        sizes = [3000] * 95 + [15_000] * 5
        found = allocation.allocate(self.SHAPE, job_tokens=sizes, **options)
        assert [row["context_tokens"] for row in found["rows"]] == [16_384, 8192, 5376, 4096]
        assert found["proposed"] == {"slots": 4, "context_tokens": 4096, "served_milli": 950}
        strict = allocation.allocate(self.SHAPE, job_tokens=sizes, serve_milli=960, **options)
        assert strict["proposed"]["slots"] == 1
        none = allocation.allocate(self.SHAPE, job_tokens=[40_000], **options)
        assert (none["proposed"], none["reason"]) == (None, "no_division_serves_enough")
        with pytest.raises(Refusal, match="job_sizes_missing"):
            allocation.allocate(self.SHAPE, job_tokens=[], **options)


class Simulation(unittest.TestCase):
    def test_same_scenario_gives_the_same_record(self) -> None:
        raw = compare.build("single-sequential", seed=1, gap_ms=300_000, count=20)
        assert simulate.run(raw) == simulate.run(raw)

    def test_every_topology_survives_every_fault(self) -> None:
        for name, (_, workers, _) in compare.topologies().items():
            faults = [
                {"at_ms": 600_000 * (i + 1) + 1000 * j, "kind": kind, "worker_id": worker, "for_ms": 200_000}
                for i, kind in enumerate(f for f in simulate.FAULTS if f != "broken")  # see `Broken`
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
