"""A long history changes neither the answers of the queue nor what they cost."""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from inference.benchmark_queue_deadlines import run as deadline_work
from inference.benchmark_queue_selectivity import JoinedPending, contention
from inference.support import GIB, sha

from gefi_model.adapters.inference.capacity import history
from gefi_model.adapters.inference.capacity.coordinator import INDEXES, Admission, Coordinator, WorkerClient, job
from gefi_model.adapters.inference.capacity.health import Health
from gefi_model.adapters.inference.capacity.history import Plain
from gefi_model.adapters.inference.profiling.canon import Refusal

MODELS = [sha("one"), sha("two")]


def manifest(name: str, model: str | None = MODELS[0], **changes: Any) -> Any:
    kind = {"kind": "inference", "profile_digest": model, "weight_bytes": 6 * GIB} if model else {"kind": "execution"}
    fixed: dict[str, Any] = {"job_id": name, "input_digest": sha(name), "base_commit": "a" * 40, "run_bytes": 2 * GIB}
    return job(**fixed | kind | changes)


class Site:
    """One queue with three workers, which can be closed and opened again."""

    def __init__(self, path: Path, make: type[Coordinator] = Coordinator, **options: Any) -> None:
        self.now, self.path, self.make, self.options = 0, path, make, options
        self.workers: dict[str, Any] = {
            name: {"key": sha(name).encode(), "host_id": host, "kinds": kinds, "slots": slots, "profiles": MODELS}
            for name, host, kinds, slots in (
                ("w1", "a", ["inference", "execution"], 2),
                ("w2", "b", ["inference"], 1),
                ("w3", "a", ["execution"], 1),
            )
        }
        self.workers["w2"]["profiles"] = MODELS[:1]
        self.seq = dict.fromkeys(self.workers, 0)
        self.instance = dict.fromkeys(self.workers, 0)
        self.resident: dict[str, str | None] = dict.fromkeys(self.workers)
        self.leases: dict[str, list[Any]] = {name: [] for name in self.workers}
        self.open()

    def open(self) -> None:
        hosts = {"a": 24 * GIB, "b": 24 * GIB}
        self.queue = self.make(self.path, hosts=hosts, workers=self.workers, now_ms=lambda: self.now, **self.options)

    def call(self, name: str, action: Any) -> Any:
        """What a worker does and hears, whether it is accepted or refused."""
        client = WorkerClient(
            name, sha(name).encode(), self.queue.handle, lambda: self.now, f"i{self.instance[name]}", self.seq[name] + 1
        )
        try:
            return action(client)
        except Refusal as error:
            return error.reason
        finally:
            self.seq[name] = client.seq


def play(site: Site, seed: int, steps: int = 400) -> list[Any]:
    """The same requests for the same seed. Time often stands still, so that many jobs share one moment."""
    draw = random.Random(seed)  # noqa: S311 - a fixed draw, no secret
    said: list[Any] = []
    for name in site.workers:
        said.append(site.call(name, lambda client: client.call("register")))
    for step in range(steps):
        site.now += draw.choice((0, 0, 0, 1, 500, 5_000, 40_000))
        what, name = draw.random(), draw.choice(list(site.workers))
        held = site.leases[name]
        if what < 0.4:
            model = draw.choice((*MODELS, None))
            tenant, project = f"t{draw.randrange(3)}", f"p{draw.randrange(3)}"
            within = draw.choice((None, None, 20_000))
            number = draw.randrange(step + 1) if draw.random() < 0.05 else step
            try:
                said.append(
                    site.queue.submit(
                        manifest(f"j{number}", model, max_attempts=2),
                        tenant=tenant,
                        project=project,
                        start_within_ms=within,
                    )
                )
            except Refusal as error:
                said.append(error.reason)
        elif what < 0.65:
            found = site.call(name, lambda client: client.claim(site.resident[name]))  # noqa: B023
            said.append(found)
            if isinstance(found, dict):
                held.append(found)
                if found["load"] != "none":
                    site.resident[name] = found["manifest"]["profile_digest"]
        elif what < 0.88 and held:
            lease = held.pop(draw.randrange(len(held)))
            said.append(site.call(name, lambda client: client.complete(lease, sha("result"))))  # noqa: B023
        elif what < 0.93 and held:
            lease, reason = held.pop(), draw.choice(("crashed", "shutdown"))
            said.append(site.call(name, lambda client: client.release(lease, reason)))  # noqa: B023
        elif what < 0.95:
            site.instance[name] += 1
            site.resident[name], site.leases[name] = None, []
            said.append(site.call(name, lambda client: client.call("register")))
        elif what < 0.98:
            try:
                said.append(site.queue.cancel(f"j{draw.randrange(max(0, step - 15), step + 1)}"))
            except Refusal as error:
                said.append(error.reason)
        elif what < 0.99:
            site.queue.close()
            site.open()
        said.append([site.queue.outlook(kind, last=draw.choice((1, 7, 50))) for kind in ("inference", "execution")])
        said.append(site.queue.pressure())
    return [*said, site.queue.jobs(), site.queue.events(), site.queue.health()]


RULES: dict[str, Any] = {
    "plain": {},
    "health": {"health": Health(failures=2, rest_ms=30_000, most_ms=90_000, elsewhere_ms=10_000)},
    "limits": {"admission": Admission(max_queue=30, high=12, low=6, tenant_queue=6, tenant_running=2)},
    "fifo": {"policy": "fifo"},
}


@pytest.mark.parametrize("rules", RULES)
@pytest.mark.parametrize("seed", range(2))
def test_both_ways_give_the_same_queue(tmp_path: Path, rules: str, seed: int) -> None:
    sites = [Site(tmp_path / f"{make.__name__}.db", make, **RULES[rules]) for make in (Coordinator, Plain)]
    fast, slow = (play(site, seed) for site in sites)
    assert fast == slow
    kinds = {event["kind"] for event in sites[0].queue.events()}
    assert {"leased", "done", "requeued", "cancelled", "expired"} <= kinds, "the stream has to reach these"
    assert any(
        row["estimated_wait_ms"] for found in fast if isinstance(found, list) for row in found[:2] if "samples" in row
    )
    assert sites[0].queue.check() == []
    for site in sites:
        site.queue.close()


def test_the_work_does_not_grow_with_the_history() -> None:
    """Counted in steps of the database and in manifests, so that it does not depend on the machine."""
    few, many = (history.measure(size, plain=False, rounds=6) for size in (200, 4_000))
    for name in ("outlook", "claim"):
        assert many[name]["database_steps"] <= few[name]["database_steps"] + 200
        assert many[name]["manifests_decoded"] == few[name]["manifests_decoded"]
    assert many["outlook"]["manifests_decoded"] == 0
    control = history.measure(4_000, plain=True, rounds=6)
    assert control["outlook"]["manifests_decoded"] == 4_000 + history.WAITING
    assert control["claim"]["database_steps"] > 10 * many["claim"]["database_steps"]
    assert control["answers_digest"] == many["answers_digest"]


def test_mixed_workers_skip_manifests_they_cannot_use() -> None:
    old = history.measure(200, plain=False, rounds=6, mixed=True, scan_pending=True)
    new = history.measure(200, plain=False, rounds=6, mixed=True)
    assert new["answers_digest"] == old["answers_digest"]
    assert new["claim"]["manifests_decoded"] * 10 < old["claim"]["manifests_decoded"]
    assert new["outlook"]["manifests_decoded"] == 0
    assert any("jobs_waiting_profile" in step for step in new["pending_query_plan"])


@pytest.mark.parametrize("eligible_every", [1, 11])
def test_one_profile_does_not_sort_matching_positions(eligible_every: int) -> None:
    old = history.measure(200, False, 6, mixed=True, eligible_every=eligible_every, indexed=JoinedPending)
    new = history.measure(200, False, 6, mixed=True, eligible_every=eligible_every)
    assert new["answers_digest"] == old["answers_digest"]
    assert new["claim"]["manifests_decoded"] == old["claim"]["manifests_decoded"]
    assert new["claim"]["database_steps"] < old["claim"]["database_steps"]
    assert any("TEMP B-TREE" in step for step in old["pending_query_plan"])
    assert all("TEMP B-TREE" not in step for step in new["pending_query_plan"])


def test_overlapping_workers_enforce_tenant_caps_and_cancel_without_requeue() -> None:
    result = contention(Coordinator, 1_000, 6)
    assert result["completed"] == 23
    assert result["cancelled_while_leased"] == result["cancelled_while_waiting"] == 1
    assert result["claims_per_tenant"] == dict.fromkeys(("t0", "t1", "t2", "t3"), 6)


def test_pending_index_is_optional_for_ordered_placement(tmp_path: Path) -> None:
    site = Site(tmp_path / "queue.db")
    for i, profile in enumerate((MODELS[1], None, MODELS[0], MODELS[1], None, MODELS[0])):
        site.queue.submit(manifest(f"j{i}", profile))
    assert [row["job_id"] for row in site.queue._pending(site.workers["w2"])] == ["j2", "j5"]
    site.queue.db.execute("DROP INDEX jobs_waiting_profile")
    assert [row["job_id"] for row in site.queue._pending(site.workers["w2"])] == ["j2", "j5"]
    site.queue.rebuild()
    assert [row["job_id"] for row in site.queue._pending(site.workers["w2"])] == ["j2", "j5"]
    assert site.queue.check() == []
    site.queue.close()


def names(queue: Coordinator) -> set[str]:
    found = queue.db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    return {row[0] for row in found} & INDEXES.keys()


def test_idle_deadline_work_is_bounded() -> None:
    found = deadline_work(finished=1000, active=1000, rounds=1)
    assert found["current"]["sqlite_steps"] < found["scan"]["sqlite_steps"] // 10


@pytest.mark.parametrize("make", [Coordinator, Plain])
def test_due_jobs_keep_submission_order_across_restart(tmp_path: Path, make: type[Coordinator]) -> None:
    site = Site(tmp_path / "queue.db", make, policy="fifo")
    for name, lease_ms in (("first", 1500), ("second", 1000)):
        site.queue.submit(manifest(name, lease_ms=lease_ms, max_attempts=2))
    for name in ("w1", "w2"):
        assert site.call(name, lambda client: client.call("register"))["status"] == "registered"
        assert site.call(name, lambda client: client.claim()) is not None
    for name, within in (("early-position", 1500), ("late-position", 1000), ("no-deadline", None)):
        site.queue.submit(manifest(name), start_within_ms=within)

    site.queue.close()
    site.open()
    site.now = 999
    assert site.queue.next_expiry_ms() == site.queue.next_due_ms() == 1000
    assert site.queue.expire() == 0
    # Both times have elapsed, in the reverse order of submission.
    site.now = 1500
    assert site.queue.expire() == 4
    assert site.queue.next_due_ms() is None
    assert site.queue.expire() == 0
    transitions = [(event["kind"], event["job_id"]) for event in site.queue.events()][-4:]
    assert transitions == [
        ("requeued", "first"),
        ("requeued", "second"),
        ("expired", "early-position"),
        ("expired", "late-position"),
    ]
    patient = site.queue.job("no-deadline")
    assert patient is not None
    assert patient["state"] == "queued"
    site.queue.close()


def test_a_file_without_indexes_is_brought_up_to_date_and_back(tmp_path: Path) -> None:
    site = Site(tmp_path / "queue.db", Plain)
    play(site, 1, 120)
    jobs = site.queue.jobs()
    assert names(site.queue) == set()
    site.queue.close()
    site.make = Coordinator
    site.open()
    assert names(site.queue) == set(INDEXES)
    assert site.queue.jobs() == jobs
    new = [site.queue.outlook(kind) for kind in ("inference", "execution")]
    site.queue.close()
    site.make = Plain  # the way back
    site.open()
    assert [site.queue.outlook(kind) for kind in ("inference", "execution")] == new
    assert site.queue.jobs() == jobs
    site.queue.close()


def test_an_interrupted_build_is_finished_by_the_next_start(tmp_path: Path) -> None:
    site = Site(tmp_path / "queue.db", Plain)
    play(site, 2, 120)
    db = site.queue.db
    steps = iter(range(3))
    db.set_progress_handler(lambda: next(steps, None) is None, 50)
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        Coordinator._index(site.queue)  # stopped inside the first index
    db.set_progress_handler(None, 0)
    assert names(site.queue) == set()

    def refuse(action: int, name: str | None, *_: Any) -> int:
        second = action == sqlite3.SQLITE_CREATE_INDEX and name == "jobs_tenant_turn"
        return sqlite3.SQLITE_DENY if second else sqlite3.SQLITE_OK

    db.set_authorizer(refuse)
    with pytest.raises(sqlite3.DatabaseError):
        Coordinator._index(site.queue)  # stopped between the first and the second
    db.set_authorizer(None)
    assert names(site.queue) == {"jobs_history"}
    assert site.queue.check() == []
    expected = [site.queue.outlook("inference"), site.queue.jobs()]
    site.queue.close()
    site.make = Coordinator
    site.open()
    assert names(site.queue) == set(INDEXES)
    assert [site.queue.outlook("inference"), site.queue.jobs()] == expected
    site.queue.close()


def test_an_index_that_disagrees_is_found_and_made_again(tmp_path: Path) -> None:
    site = Site(tmp_path / "queue.db")
    play(site, 3, 120)
    db, held = site.queue.db, "type = 'index' AND name = 'jobs_history'"
    row = tuple(db.execute(f"SELECT * FROM sqlite_master WHERE {held}").fetchone())  # noqa: S608
    # Take the index out of the schema, change a job behind its back and put it in again.
    db.execute("PRAGMA writable_schema = ON")
    db.execute(f"DELETE FROM sqlite_master WHERE {held}")  # noqa: S608
    site.queue.close()
    db = sqlite3.connect(site.path, isolation_level=None)
    db.execute("UPDATE jobs SET finished_ms = finished_ms + 7 WHERE state = 'done'")
    db.execute("PRAGMA writable_schema = ON")
    db.execute("INSERT INTO sqlite_master VALUES (?, ?, ?, ?, ?)", row)
    db.close()
    site.open()
    jobs = site.queue.jobs()
    assert site.queue.check() != []
    site.queue.rebuild()
    assert site.queue.check() == []
    assert site.queue.jobs() == jobs
    found = site.queue.outlook("inference")
    site.queue.close()
    site.make = Plain
    site.open()
    assert site.queue.outlook("inference") == found
    site.queue.close()


def test_a_damaged_manifest_is_named(tmp_path: Path) -> None:
    site = Site(tmp_path / "queue.db", Plain)
    site.queue.submit(manifest("j1"))
    site.queue.db.execute("UPDATE jobs SET manifest = '{'")
    site.queue.close()
    site.make = Coordinator
    with pytest.raises(Refusal, match=r"^queue_manifest_damaged"):
        site.open()


def test_a_rebuild_that_fails_keeps_the_indexes_that_were_there(tmp_path: Path) -> None:
    site = Site(tmp_path / "queue.db")
    site.queue.submit(manifest("j1"))
    damaged = {"jobs_history", "jobs_waiting_profile"}
    for name in damaged:
        site.queue.db.execute(f"DROP INDEX {name}")
    site.queue.db.execute("UPDATE jobs SET manifest = '{'")
    before = names(site.queue)
    assert before == set(INDEXES) - damaged
    with pytest.raises(Refusal, match=r"^queue_manifest_damaged"):
        site.queue.rebuild()
    assert names(site.queue) == before
    assert not site.queue.db.in_transaction
    site.queue.close()


@pytest.mark.parametrize("last", [0, -1, 1001, True, None, 5.0])
def test_the_number_of_samples_has_limits(tmp_path: Path, last: Any) -> None:
    site = Site(tmp_path / "queue.db")
    with pytest.raises(Refusal, match=r"^outlook_samples_"):
        site.queue.outlook("inference", last=last)
    site.queue.close()


def test_the_published_measurement() -> None:
    record = json.loads((Path(__file__).parents[2] / "experiments/capacity/queue-history.json").read_text())
    assert (record["evidence_class"], record["integration"], record["same_answers"]) == ("measured", "mock", True)
    rows = {(row["finished_jobs"], row["way"]): row for row in record["rows"]}
    fast, slow = rows[100_000, "indexed"], rows[100_000, "whole_history"]
    assert fast["outlook"]["manifests_decoded"] == 0
    assert fast["answers_digest"] == slow["answers_digest"]
    text = json.dumps(record)
    assert not any(f'"{private}' in text for private in ("t0", "p0", "job-")), "no tenant, project or job in a metric"


def test_of_jobs_that_ended_together_the_later_ones_count(tmp_path: Path) -> None:
    found = []
    for make in (Coordinator, Plain):
        site = Site(tmp_path / f"{make.__name__}.db", make)
        for number in range(12):
            site.queue.submit(manifest(f"j{number}"))
        site.queue.db.execute(
            "UPDATE jobs SET state = 'done', finished_ms = 1000, started_ms = 1000 - position * position"
        )
        found.append([site.queue.outlook("inference", last=last)["service_ms_p50"] for last in (5, 6, 12)])
        site.queue.close()
    assert found == [[100, 100, 49], [100, 100, 49]]


def test_a_project_that_was_served_long_ago_is_found_at_once(tmp_path: Path) -> None:
    """It waits behind thousands of jobs of its own tenant."""
    site = Site(tmp_path / "queue.db")
    history.fill(site.queue, 3_000)
    site.queue.db.execute("UPDATE jobs SET tenant = 't0', project = CASE position WHEN 1 THEN 'old' ELSE 'new' END")
    steps = [0]

    def step() -> int:
        steps[0] += 1
        return 0

    site.queue.db.set_progress_handler(step, 1)
    served, within = site.queue._served({("t0", "old")})
    site.queue.db.set_progress_handler(None, 0)
    assert (served, within) == ({"t0": 2_999_010}, {("t0", "old"): 10})
    assert steps[0] < 100
    site.queue.close()
