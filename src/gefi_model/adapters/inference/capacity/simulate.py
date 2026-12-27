"""Discrete-event simulation of host topologies on one frozen task mix. Every result is `synthetic`.

The real coordinator, placement rule, signed messages and worker client run here; only hardware is simulated. Speeds,
power, prices and reviewer time are declared inputs, so results compare topologies under those assumptions and predict
no real machine.

One engineering task is an inference job, then a test job, then human review. A rejected task repeats up to its limit.
Simplifications: a job's speed is fixed when it starts, from the load on its host at that moment, and the prompt cache
is not modelled. A job that starts alone keeps its full speed when others join, which favours sharing a host a little.
"""

from __future__ import annotations

import contextlib
import hashlib
import heapq
import random
from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

from gefi_model.adapters.inference.capacity.coordinator import Coordinator, WorkerClient, job
from gefi_model.adapters.inference.capacity.health import Health
from gefi_model.adapters.inference.profiling.canon import (
    Record,
    Refusal,
    ceil_div,
    digest,
    need_int,
    need_keys,
    percentile,
    seal,
)

SCHEMA = "gefi.model.capacity-run.v1"
SCENARIO_SCHEMA = "gefi.model.capacity-scenario.v1"
# `broken`: every inference job fails after a few seconds, so the worker is always free for the next one.
BROKEN_MS = 5000
FAULTS = ("disconnect", "crash", "slow_disk", "pressure", "duplicate_completion", "wrong_digest", "broken")
HOST = ("budget_bytes", "load_bytes_per_s", "idle_mw", "active_mw", "price_microusd", "lifetime_s")
MODEL = ("weight_bytes", "run_bytes", "prefill_milli_tps", "decode_milli_tps")
RATES = ("electricity_microusd_per_kwh", "review_microusd_per_hour", "delay_microusd_per_hour")
COMMIT = "0" * 40
RESTS = ("worker_resting", "worker_on_probation")
Tag = tuple[str, int]  # job id and fence
Span = tuple[str, int, str, int, int]  # job id, fence, host, start and end in ms


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def task_mix(
    *, seed: int, count: int, mean_gap_ms: int, models: Any, accept_milli: int, max_tries: int = 2
) -> list[Record]:
    """A frozen list of tasks. Acceptance per try is drawn here, so every topology faces the same luck."""
    rng, now = random.Random(seed), 0  # noqa: S311 - a repeatable workload, not a secret
    tasks: list[Record] = []
    for index in range(count):
        now += round(rng.expovariate(1 / mean_gap_ms))
        tasks.append(
            {
                "task_id": f"t{index:05d}",
                "arrive_ms": now,
                "model": models[rng.randrange(len(models))],
                "prompt_tokens": rng.randrange(2000, 12000),
                "output_tokens": rng.randrange(300, 2500),
                "test_ms": rng.randrange(20_000, 180_000),
                "review_ms": rng.randrange(120_000, 600_000),
                "accepted": [rng.randrange(1000) < accept_milli for _ in range(max_tries)],
            }
        )
    return tasks


def scenario(
    *,
    name: str,
    hosts: Any,
    workers: Any,
    models: Any,
    tasks: list[Record],
    rates: Record,
    policy: str = "locality",
    reviewers: int = 1,
    batch_milli: Any = None,
    contention_milli: int = 700,
    faults: Sequence[Record] = (),
    lease_ms: int = 60_000,
    test_bytes: int = 4 << 30,
    fair: bool = True,
    health: Record | None = None,
) -> Record:
    """`workers` is {worker_id: {host_id, kinds, slots, models}}.

    `batch_milli[n-1]` is the speed of each of n parallel requests on one host, in one worker or in several. A task may
    name its `tenant` and `project`; without `fair` the queue is not told and treats all tasks alike.
    `contention_milli` is the inference speed while tests run on the same host, and the speed of tests while inference
    runs there. Both in thousandths.
    """
    for item in hosts.values():
        need_keys(item, "host", HOST)
    for item in models.values():
        need_keys(item, "model", MODEL)
    need_keys(rates, "rates", RATES)
    for fault in faults:
        need_keys(fault, "fault", ("at_ms", "kind", "worker_id", "for_ms"))
        if fault["kind"] not in FAULTS or fault["worker_id"] not in workers:
            raise Refusal("fault_malformed")
    need_int(contention_milli, "contention_milli", 1, 1000)
    batch = batch_milli or [1000]
    for host in hosts:
        here = sum(w["slots"] for w in workers.values() if w["host_id"] == host and "inference" in w["kinds"])
        if here > len(batch):
            raise Refusal("batch_speed_missing")
    raw = {
        "schema": SCENARIO_SCHEMA,
        "name": name,
        "hosts": hosts,
        "workers": workers,
        "models": models,
        "tasks": tasks,
        "rates": rates,
        "policy": policy,
        "reviewers": reviewers,
        "batch_milli": batch,
        "contention_milli": contention_milli,
        "faults": list(faults),
        "lease_ms": lease_ms,
        "test_bytes": test_bytes,
        "fair": fair,
    }
    return raw if health is None else {**raw, "health": health}  # so that earlier scenarios keep their digest


class _Worker:
    def __init__(self, sim: _Simulation, name: str, spec: Record) -> None:
        self.sim, self.name, self.spec, self.starts = sim, name, spec, 0
        self.key = sha(f"simulated key {name}").encode()
        self.offline_until = self.slow_until = self.pressure_until = self.down_until = self.broken_until = 0
        self.duplicate = self.wrong_digest = False
        self.seq = 1
        self.start()

    def start(self) -> None:
        self.starts += 1
        self.running: dict[Tag, Record] = {}
        self.resident: str | None = None
        self.registered = False
        self.client = WorkerClient(self.name, self.key, self.send, lambda: self.sim.now, f"run-{self.starts}", self.seq)

    def send(self, raw: bytes) -> bytes | None:
        return None if self.sim.now < self.offline_until else self.sim.coordinator.handle(raw)

    def poll(self) -> None:
        now = self.sim.now
        if now < self.down_until:
            return
        try:
            if not self.registered:
                self.client.call("register")
                self.registered = True
            while len(self.running) < self.spec["slots"]:
                pressure = "warn" if now < self.pressure_until else "normal"
                lease = self.client.claim(self.resident, pressure)
                if lease is None:
                    break
                self.begin(lease)
        except Refusal as error:
            if error.reason not in ("coordinator_unreachable", "worker_memory_pressure", "worker_slots_full", *RESTS):
                raise
            if error.reason not in RESTS:  # `next_due_ms` tells when a rest ends
                self.sim.after(5000, self.poll)  # nothing else would wake this worker
        finally:
            self.seq = self.client.seq + 1

    def begin(self, lease: Record) -> None:
        sim, manifest = self.sim, lease["manifest"]
        host = sim.scenario["hosts"][self.spec["host_id"]]
        name, tag = manifest["job_id"], (manifest["job_id"], lease["fence"])
        contended = (
            sim.scenario["contention_milli"] if sim.busy(self.spec["host_id"], other_than=manifest["kind"]) else 1000
        )
        task = sim.tasks[name.rsplit(".", 2)[0]]
        load_ms = 0
        if manifest["kind"] == "inference":
            model = sim.scenario["models"][task["model"]]
            if lease["load"] in ("cold", "swap", "clean"):
                speed = host["load_bytes_per_s"] // (10 if sim.now < self.slow_until else 1)
                load_ms = ceil_div(manifest["weight_bytes"] * 1000, speed)
            self.resident = manifest["profile_digest"]
            share = sim.scenario["batch_milli"][sim.requests(self.spec["host_id"])] * contended
            work = ceil_div(task["prompt_tokens"] * 10**6, model["prefill_milli_tps"]) + ceil_div(
                task["output_tokens"] * 10**6, model["decode_milli_tps"]
            )
            duration = load_ms + ceil_div(work * 10**6, share)
            if sim.now < self.broken_until:
                self.running[tag] = {"lease": lease, "from": sim.now, "kind": manifest["kind"]}
                sim.note_start(tag, self, lease["load"])
                return sim.after(BROKEN_MS, lambda: self.fail(tag))
        else:
            if lease["load"] == "evict":
                self.resident = None
            duration = ceil_div(task["test_ms"] * 1000, contended)
        self.running[tag] = {"lease": lease, "from": sim.now, "kind": manifest["kind"]}
        sim.note_start(tag, self, lease["load"])
        sim.after(duration, lambda: self.end(tag))
        sim.after(manifest["lease_ms"] // 3, lambda: self.beat(tag))

    def fail(self, tag: Tag) -> None:
        if tag in self.running:
            self.stop(tag, "runtime-failed")

    def beat(self, tag: Tag) -> None:
        item = self.running.get(tag)
        if item is None:
            return
        going, limit = self.client.heartbeat(item["lease"]), item["lease"]["stop_at_ms"]
        self.seq = self.client.seq + 1
        if not going or self.sim.now >= limit:
            self.stop(tag)
        else:
            self.sim.after(
                max(1, min(item["lease"]["manifest"]["lease_ms"] // 3, limit - self.sim.now)), lambda: self.beat(tag)
            )

    def stop(self, tag: tuple[str, int], release: Any = None) -> None:
        """Stop local work. Tell the coordinator only when there is a reason to give the job back early."""
        item = self.running.pop(tag)
        self.sim.note_stop(tag)
        if release:
            with contextlib.suppress(Refusal):  # unreachable: the lease simply expires
                self.client.release(item["lease"], release)
            self.seq = self.client.seq + 1
        self.sim.wake()

    def end(self, tag: Tag) -> None:
        item = self.running.get(tag)
        if item is None:
            return
        lease, result = item["lease"], sha(f"result {tag[0]}")
        if self.wrong_digest:
            self.wrong_digest = False
            reference = {**self.client._reference(lease), "manifest_digest": sha("another manifest")}
            try:
                self.client.call("complete", **reference, result_digest=result)
            except Refusal as error:
                self.sim.refusals.append(error.reason)
            return self.stop(tag, "digest-mismatch")
        try:
            self.client.complete(lease, result)
            if self.duplicate:
                self.duplicate = False
                self.client.complete(lease, result)
        except Refusal as error:
            self.sim.refusals.append(error.reason)
            if error.reason == "coordinator_unreachable" and self.sim.now < lease["stop_at_ms"]:
                self.seq = self.client.seq + 1
                return self.sim.after(1000, lambda: self.end(tag))  # keep the result and retry inside the lease
        self.seq = self.client.seq + 1
        self.running.pop(tag, None)
        self.sim.note_stop(tag)
        self.sim.settle(tag[0])
        self.sim.wake()

    def fault(self, kind: str, for_ms: int) -> None:
        until = self.sim.now + for_ms
        if kind == "disconnect":
            self.offline_until = until
        elif kind == "broken":
            self.broken_until = until
        elif kind == "slow_disk":
            self.slow_until = until
        elif kind == "duplicate_completion":
            self.duplicate = True
        elif kind == "wrong_digest":
            self.wrong_digest = True
        elif kind == "pressure":
            self.pressure_until = until
            for tag in [t for t, item in self.running.items() if item["kind"] == "inference"]:
                self.stop(tag, "memory-pressure")
        elif kind == "crash":
            for tag in list(self.running):
                self.sim.note_stop(tag)
            self.down_until = until
            self.start()
        self.sim.after(for_ms, self.poll)


class _Simulation:
    def __init__(self, raw: Record) -> None:
        self.scenario, self.now, self.order = raw, 0, 0
        self.heap: list[tuple[int, int, Callable[[], Any]]] = []
        self.tasks = {t["task_id"]: t for t in raw["tasks"]}
        self.spans: list[Span] = []
        self.active: dict[Tag, tuple[str, int]] = {}
        self.refusals: list[str] = []
        self.loads = {"resident": 0, "cold": 0, "swap": 0, "clean": 0, "none": 0, "evict": 0}
        self.review_free = [0] * raw["reviewers"]
        self.done: dict[str, tuple[bool, int]] = {}
        self.review_waits: list[int] = []
        self.reviewed_ms, self.waking = 0, False
        self.expiry_check: int | None = None
        self.profiles = {name: sha(f"simulated profile {name}") for name in raw["models"]}
        self.workers: dict[str, _Worker] = {}
        specs = {
            name: {
                "key": sha(f"simulated key {name}").encode(),
                "host_id": w["host_id"],
                "kinds": w["kinds"],
                "slots": w["slots"],
                "profiles": [self.profiles[m] for m in w["models"]],
            }
            for name, w in raw["workers"].items()
        }
        self.coordinator = Coordinator(
            ":memory:",
            hosts={h: item["budget_bytes"] for h, item in raw["hosts"].items()},
            workers=specs,
            now_ms=lambda: self.now,
            policy=raw["policy"],
            max_queue=10**6,
            health=Health(**raw["health"]) if "health" in raw else None,
        )
        self.workers = {name: _Worker(self, name, spec) for name, spec in raw["workers"].items()}

    def after(self, delay: int, action: Callable[[], Any]) -> None:
        self.order += 1
        heapq.heappush(self.heap, (self.now + delay, self.order, action))

    def wake(self) -> None:
        """Let every worker look for work once, after the current event."""
        if not self.waking:
            self.waking = True
            self.after(0, self._wake)

    def _wake(self) -> None:
        self.waking = False
        for worker in self.workers.values():
            worker.poll()
        self._watch_expiry()

    def _watch_expiry(self) -> None:
        due = self.coordinator.next_due_ms()
        if due is not None and (self.expiry_check is None or self.expiry_check <= self.now or due < self.expiry_check):
            at = max(due, self.now + 1)
            self.expiry_check = at
            self.after(at - self.now, self._expire)

    def _expire(self) -> None:
        if self.coordinator.expire() or "health" in self.scenario:
            self.wake()
        self._watch_expiry()

    def busy(self, host_id: str, other_than: str) -> bool:
        return any(
            item["kind"] != other_than
            for w in self.workers.values()
            if w.spec["host_id"] == host_id
            for item in w.running.values()
        )

    def requests(self, host_id: str) -> int:
        """Inference requests that run on a host now."""
        return sum(
            item["kind"] == "inference"
            for w in self.workers.values()
            if w.spec["host_id"] == host_id
            for item in w.running.values()
        )

    def note_start(self, tag: tuple[str, int], worker: _Worker, load: str) -> None:
        self.loads[load] += 1
        self.active[tag] = (worker.spec["host_id"], self.now)

    def note_stop(self, tag: Tag) -> None:
        host, started = self.active.pop(tag)
        self.spans.append((tag[0], tag[1], host, started, self.now))

    def submit(self, task: Record, attempt: int, kind: str) -> None:
        model = self.scenario["models"][task["model"]]
        inference = kind == "inference"
        self.coordinator.submit(
            job(
                job_id=f"{task['task_id']}.{attempt}.{kind}",
                kind=kind,
                input_digest=sha(f"{task['task_id']} {attempt}"),
                base_commit=COMMIT,
                run_bytes=model["run_bytes"] if inference else self.scenario["test_bytes"],
                weight_bytes=model["weight_bytes"] if inference else 0,
                profile_digest=self.profiles[task["model"]] if inference else None,
                lease_ms=self.scenario["lease_ms"],
                max_attempts=5,
            ),
            tenant=task.get("tenant", "default") if self.scenario["fair"] else "default",
            project=task.get("project", "default") if self.scenario["fair"] else "default",
        )
        self.wake()

    def settle(self, job_id: str) -> None:
        row = self.coordinator.job(job_id)
        if row is None or row["state"] != "done":
            return
        task_id, number, kind = job_id.rsplit(".", 2)
        task, attempt = self.tasks[task_id], int(number)
        if kind == "inference":
            return self.submit(task, attempt, "execution")
        slot = min(range(len(self.review_free)), key=self.review_free.__getitem__)
        start = max(self.now, self.review_free[slot])
        self.review_free[slot] = start + task["review_ms"]
        self.review_waits.append(start - self.now)
        self.reviewed_ms += task["review_ms"]
        self.after(self.review_free[slot] - self.now, lambda: self.reviewed(task, attempt))

    def reviewed(self, task: Record, attempt: int) -> None:
        if task["accepted"][attempt] or attempt + 1 == len(task["accepted"]):
            self.done[task["task_id"]] = (task["accepted"][attempt], self.now)
        else:
            self.submit(task, attempt + 1, "inference")

    def fault(self, fault: Record) -> None:
        self.workers[fault["worker_id"]].fault(fault["kind"], fault["for_ms"])

    def run(self) -> Record:
        for task in self.scenario["tasks"]:
            self.after(task["arrive_ms"], partial(self.submit, task, 0, "inference"))
        for fault in self.scenario["faults"]:
            self.after(fault["at_ms"], partial(self.fault, fault))
        limit = max((t["arrive_ms"] for t in self.scenario["tasks"]), default=0) + 30 * 86_400_000
        last = 0
        while self.heap and len(self.done) < len(self.tasks):
            self.now, _, action = heapq.heappop(self.heap)
            if self.now > limit:
                break
            action()
            last = self.now
        return self.report(last)

    def report(self, end: int) -> Record:
        hosts, rates, jobs = self.scenario["hosts"], self.scenario["rates"], self.coordinator.jobs()
        waits: dict[str, list[int]] = {"inference": [], "execution": []}
        tenants: dict[str, list[int]] = {}
        projects: dict[str, list[int]] = {}
        seen: set[str] = set()
        submitted = {row["job_id"]: row["submitted_ms"] for row in jobs}
        for event in self.coordinator.events("leased"):
            if event["job_id"] not in seen:
                seen.add(event["job_id"])
                wait = event["at_ms"] - submitted[event["job_id"]]
                waits[event["job_id"].rsplit(".", 1)[1]].append(wait)
                task = self.tasks[event["job_id"].rsplit(".", 2)[0]]
                tenants.setdefault(task.get("tenant", "default"), []).append(wait)
                if "project" in task:
                    projects.setdefault(task["project"], []).append(wait)
        busy = {host: _union([(a, b) for _, _, h, a, b in self.spans if h == host]) for host in hosts}
        energy = sum(
            ceil_div(item["idle_mw"] * end + (item["active_mw"] - item["idle_mw"]) * busy[host], 1000)
            for host, item in hosts.items()
        )
        times = [at - self.tasks[name]["arrive_ms"] for name, (_, at) in self.done.items()]
        accepted = sum(ok for ok, _ in self.done.values())
        cost = {
            "hardware": sum(
                ceil_div(item["price_microusd"] * end, item["lifetime_s"] * 1000) for item in hosts.values()
            ),
            "energy": ceil_div(rates["electricity_microusd_per_kwh"] * energy, 3_600_000_000),
            "review": ceil_div(rates["review_microusd_per_hour"] * self.reviewed_ms, 3_600_000),
            "delay": ceil_div(rates["delay_microusd_per_hour"] * sum(times), 3_600_000),
        }
        events = [e["kind"] for e in self.coordinator.events()]
        body = {
            "schema": SCHEMA,
            "evidence_class": "synthetic",
            "scenario": self.scenario["name"],
            "scenario_digest": digest(SCENARIO_SCHEMA, self.scenario),
            "mix_digest": digest("gefi.model.task-mix.v1", self.scenario["tasks"]),
            "hosts": len(hosts),
            "end_ms": end,
            "tasks": {"planned": len(self.tasks), "finished": len(self.done), "accepted": accepted},
            "queue_ms": {kind: {"p50": percentile(v, 500), "p95": percentile(v, 950)} for kind, v in waits.items()},
            "tenant_queue_p95_ms": {name: percentile(v, 950) for name, v in sorted(tenants.items())},
            **(
                {"project_queue_p95_ms": {name: percentile(v, 950) for name, v in sorted(projects.items())}}
                if projects
                else {}
            ),
            "review_wait_ms": {"p50": percentile(self.review_waits, 500), "p95": percentile(self.review_waits, 950)},
            "task_ms": {"p50": percentile(times, 500), "p95": percentile(times, 950)},
            "accepted_per_day_milli": accepted * 86_400_000_000 // end if end else 0,
            "utilization_milli": {host: busy[host] * 1000 // end if end else 0 for host in hosts},
            "loads": self.loads,
            "energy_mj": energy,
            "cost_microusd": cost,
            "microusd_per_accepted_task": ceil_div(sum(cost.values()), accepted) if accepted else None,
            "recovery": {
                "requeued": events.count("requeued"),
                "failed": events.count("failed"),
                "duplicates_ignored": events.count("duplicate"),
                "late_completions_refused": events.count("late_completion"),
                **({"worker_rests": events.count("worker_rests")} if "health" in self.scenario else {}),
                "digest_mismatches": events.count("digest_mismatch"),
                "stopped_by_worker": self.refusals.count("lease_expired_locally"),
            },
            "safety": {
                "overlapping_runs": _overlaps(self.spans),
                "double_completions": _repeats(self.coordinator.events("done")),
            },
        }
        self.coordinator.close()
        return seal(body)


def _union(spans: list[tuple[int, int]]) -> int:
    total, reach = 0, 0
    for start, stop in sorted(spans):
        total += max(0, stop - max(start, reach))
        reach = max(reach, stop)
    return total


def _overlaps(spans: list[Span]) -> int:
    """Pairs of runs of one job that were active at the same time. Must be zero."""
    last: dict[str, int] = {}
    count = 0
    for name, _, _, start, stop in sorted(spans, key=lambda s: (s[0], s[3])):
        count += start < last.get(name, 0)
        last[name] = max(stop, last.get(name, 0))
    return count


def _repeats(events: list[Record]) -> int:
    names = [event["job_id"] for event in events]
    return len(names) - len(set(names))


def run(raw: Record) -> Record:
    return _Simulation(raw).run()
