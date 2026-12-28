"""Events, caps, scorecard, health, stopping, trust register, backup and restore. All state is synthetic."""

from __future__ import annotations

import json
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.cli import main
from gefi_model.contracts.common import Integration
from gefi_model.errors import GefiModelError
from gefi_model.ops import backup as backup_module
from gefi_model.ops.backup import COMPONENTS, KNOWLEDGE, back_up, file_of, restore
from gefi_model.ops.common import REASONS, ChainStore, stamp
from gefi_model.ops.contracts import (
    AttemptStarted,
    BackupManifest,
    CostRates,
    HealthReport,
    Reviewed,
    Scorecard,
    TaskClosed,
    Usage,
    Withdrawn,
)
from gefi_model.ops.drill import BUILD, REPO, Site, about, grant_item, knowledge_item, run_drill
from gefi_model.ops.events import DAY, SCOPE
from gefi_model.ops.score import scorecard
from gefi_model.ops.service import Operations, approved_limits, state_files

D1, D2 = "1" * 64, "2" * 64
ACCEPT = TaskClosed(decision="accepted", decision_digest=D1)
RATES = CostRates(
    energy_microusd_per_kwh=200_000,
    machine_microusd_per_hour=360_000,
    reviewer_microusd_per_hour=36_000_000,
    source="synthetic",
)


def refused(code: str, call: Callable[[], Any]) -> GefiModelError:
    with pytest.raises(GefiModelError) as caught:
        call()
    assert caught.value.code == code, caught.value
    return caught.value


@pytest.fixture
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


@pytest.fixture
def ops(site: Site) -> Operations:
    """Running, with one lesson, one note derived from it, and another lesson."""
    operations = site.operations(None)
    site.release(operations)
    for lesson, parent in (("lesson-a", None), ("note-from-a", "lesson-a"), ("lesson-b", None)):
        site.knowledge.add(lesson, parent)
    return operations


def limits(site: Site, **changes: Any) -> Any:
    return approved_limits(site.authority.limits(site.now, **changes), site.authority.ring)


def start(ops: Operations, run_id: str, task_id: str = "task-1", **changes: Any) -> int:
    repo = changes.pop("repo", REPO)
    return ops.start_run(repo=repo, task_id=task_id, run_id=run_id, **(about(task_id) | changes))


def restored(site: Site, manifest: str, noted: str | None, **changes: Any) -> Any:
    request = site.restore_request("b1", manifest, noted)
    return restore(replace(request, **changes), open_ledger=site.ledger, open_targets=site.targets, clock=site.clock)


def damage(path: Path, *sql: str) -> None:
    with closing(sqlite3.connect(path)) as conn:
        for statement in sql:
            conn.execute(statement)
        conn.commit()


# Events, scope and caps


def test_one_accepted_task_counts_once_through_retries(site: Site, ops: Operations) -> None:
    for number, outcome in enumerate(("failed", "timed_out", "succeeded"), 1):
        assert start(ops, f"run-{number}") == number
        used = Usage(queue_ms=10, inference_ms=0, test_ms=5, machine_ms=36_000, energy_mj=1_800_000, hosted_microusd=0)
        ops.events.finish(f"run-{number}", outcome, used)  # type: ignore[arg-type]
    ops.events.review("run-3", Reviewed(verdict="approved", receipt_digest=D2, reviewer_ms=100_000))
    ops.events.close_task("task-1", ACCEPT)
    refused("task_closed", lambda: ops.events.close_task("task-1", ACCEPT))
    refused("task_closed", lambda: start(ops, "run-4"))
    refused(
        "task_closed",
        lambda: ops.events.review("run-3", Reviewed(verdict="approved", receipt_digest=D2, reviewer_ms=1)),
    )
    card = scorecard(ops.events.events(), RATES)
    whole = card.rows[0]
    assert (whole.accepted_tasks, whole.attempts, whole.unsuccessful_attempts) == (1, 3, 2)
    assert (whole.queue_ms.known, whole.test_ms.known, whole.review_ms.known) == (30, 15, 100_000)
    # Three runs of 36 s at 0.36 USD an hour, 5.4 kJ at 0.20 USD a kWh, and 100 s of review at 36 USD an hour.
    assert card.cost_per_accepted_task == 3 * 3_600 + 300 + 1_000_000
    assert card.unit_cost_unavailable is None
    assert [(row.dimension, row.key) for row in card.rows] == [
        ("all", "all"),
        ("task", "task-1"),
        ("model", "none"),
        ("role", "writer"),
        ("build", BUILD),
    ]
    assert Scorecard.model_validate_json(card.canonical()) == card


def test_no_accepted_work_has_no_unit_cost(ops: Operations) -> None:
    assert scorecard(ops.events.events(), RATES).unit_cost_unavailable == "no_accepted_task"
    start(ops, "run-1")
    ops.events.finish("run-1", "failed", Usage(machine_ms=1, energy_mj=1, hosted_microusd=0))
    ops.events.close_task("task-1", TaskClosed(decision="rejected", decision_digest=D1))
    card = scorecard(ops.events.events(), RATES)
    assert (card.cost_per_accepted_task, card.unit_cost_unavailable) == (None, "no_accepted_task")
    assert card.rows[0].cost.microusd == 2  # each part is rounded up


@pytest.mark.parametrize(
    ("usage", "rates", "missing"),
    [
        (Usage(machine_ms=5, energy_mj=5), RATES, ("hosted",)),
        (Usage(machine_ms=5, hosted_microusd=0), RATES, ("energy",)),
        (Usage(energy_mj=5, hosted_microusd=0), RATES, ("machine",)),
        (Usage(machine_ms=5, energy_mj=5, hosted_microusd=0), None, ("energy", "machine")),
        (
            Usage(machine_ms=5, energy_mj=0, hosted_microusd=0),
            RATES.model_copy(update={"energy_microusd_per_kwh": None}),
            (),
        ),
    ],
)
def test_unpriced_or_unmeasured_cost_is_missing_not_zero(
    ops: Operations, usage: Usage, rates: CostRates | None, missing: tuple[str, ...]
) -> None:
    start(ops, "run-1")
    ops.events.finish("run-1", "succeeded", usage)
    ops.events.close_task("task-1", ACCEPT)
    card = scorecard(ops.events.events(), rates)
    assert card.rows[0].cost.missing == missing
    assert (card.unit_cost_unavailable == "cost_incomplete") is bool(missing)
    assert (card.rows[0].cost.microusd is None) is bool(missing)


def test_an_open_run_and_an_unread_review_time_leave_the_cost_open(ops: Operations) -> None:
    start(ops, "run-1")
    ops.events.finish("run-1", "succeeded", Usage(machine_ms=0, energy_mj=0, hosted_microusd=0))
    ops.events.review("run-1", Reviewed(verdict="inconclusive", receipt_digest=D1, reviewer_ms=None))
    start(ops, "run-2", task_id="task-2")
    whole = scorecard(ops.events.events(), RATES).rows[0]
    assert whole.open_attempts == 1
    assert whole.cost.missing == ("energy", "machine", "reviewer", "hosted")


def test_a_scorecard_is_integrated_only_when_every_run_is(ops: Operations) -> None:
    assert scorecard([]).integration is Integration.MOCK
    start(ops, "run-1", integration=Integration.INTEGRATED)
    assert scorecard(ops.events.events()).integration is Integration.INTEGRATED
    start(ops, "run-2", task_id="task-2")
    assert scorecard(ops.events.events()).integration is Integration.MOCK


def test_only_the_two_approved_repositories_are_in_scope(ops: Operations) -> None:
    assert SCOPE == ("GenerativeFinance/model", "GenerativeFinance/gefi")
    for repo in ("GenerativeFinance/other", "generativefinance/model", "someone/gefi"):
        refused("repository_denied", lambda repo=repo: start(ops, "run-1", repo=repo))  # type: ignore[misc]
    start(ops, "run-1", repo="GenerativeFinance/gefi")
    refused("event_invalid", lambda: start(ops, "run-2", role="reviewer"))  # the task belongs to the other repository


def test_a_task_accepts_only_finished_successful_work(ops: Operations) -> None:
    refused("attempt_unknown", lambda: ops.events.close_task("task-1", ACCEPT))
    start(ops, "run-1")
    refused("task_not_ready", lambda: start(ops, "run-2"))
    refused(
        "task_not_ready", lambda: ops.events.close_task("task-1", TaskClosed(decision="abandoned", decision_digest=D1))
    )
    ops.events.finish("run-1", "failed", Usage())
    refused("task_not_ready", lambda: ops.events.close_task("task-1", ACCEPT))
    refused("attempt_closed", lambda: ops.events.finish("run-1", "succeeded", Usage()))
    refused("attempt_closed", lambda: ops.events.heartbeat("run-1"))
    refused("attempt_closed", lambda: ops.events.checkpoint("run-1", "late", D1))
    refused("attempt_unknown", lambda: ops.events.heartbeat("run-9"))
    refused("event_invalid", lambda: start(ops, "run-1"))  # ids are never used twice


def test_attempts_and_machine_time_are_capped(site: Site, ops: Operations) -> None:
    ops.limits = limits(site, max_attempts=2, machine_ms_per_day=100_000)
    start(ops, "run-1", reserved_machine_ms=60_000)
    refused("machine_cap_reached", lambda: start(ops, "x", task_id="task-2", reserved_machine_ms=40_001))
    start(ops, "run-2", task_id="task-2", reserved_machine_ms=40_000)
    ops.events.finish("run-1", "failed", Usage(machine_ms=10_000))  # the unused reservation is free again
    start(ops, "run-3", reserved_machine_ms=50_000)
    ops.events.finish("run-3", "lost", Usage())  # nobody knows, so the whole reservation counts
    refused("machine_cap_reached", lambda: start(ops, "x", task_id="task-3", reserved_machine_ms=1))
    refused("attempt_limit_reached", lambda: start(ops, "run-4", reserved_machine_ms=0))
    site.now += DAY
    ops.events.finish("run-2", "failed", Usage())
    ops.limits = limits(site, machine_ms_per_day=100_000)
    start(ops, "run-5", task_id="task-3", reserved_machine_ms=60_000)  # yesterday's runs no longer count


def test_hosted_use_needs_an_approval_and_known_cost(site: Site, ops: Operations) -> None:
    hosted: dict[str, Any] = {"reserved_hosted_microusd": 600, "hosted_approval": "approval-7"}
    refused("hosted_use_not_approved", lambda: start(ops, "run-1", **hosted))
    ops.limits = limits(site, hosted_approval="approval-7", hosted_microusd_per_day=1000)
    refused("hosted_use_not_approved", lambda: start(ops, "run-1", **(hosted | {"hosted_approval": None})))
    refused("hosted_use_not_approved", lambda: start(ops, "run-1", **(hosted | {"hosted_approval": "approval-8"})))
    start(ops, "run-1", **hosted)
    refused("cost_cap_reached", lambda: start(ops, "run-2", task_id="task-2", **hosted))
    ops.events.finish("run-1", "succeeded", Usage(hosted_microusd=400))
    start(ops, "run-2", task_id="task-2", **hosted)  # exactly the cap
    ops.events.finish("run-2", "failed", Usage())  # it ran, and nobody knows what it cost
    hosted["reserved_hosted_microusd"] = 0
    refused("cost_unknown", lambda: start(ops, "run-3", task_id="task-3", **hosted))
    start(ops, "run-3", task_id="task-3")  # local work goes on


def test_a_lost_hosted_run_counts_with_its_reservation(site: Site, ops: Operations) -> None:
    ops.limits = limits(site, hosted_approval="a", hosted_microusd_per_day=1000)
    start(ops, "run-1", reserved_hosted_microusd=600, hosted_approval="a")
    ops.events.finish("run-1", "lost", Usage())
    refused(
        "cost_cap_reached",
        lambda: start(ops, "run-2", task_id="t2", reserved_hosted_microusd=401, hosted_approval="a"),
    )
    start(ops, "run-2", task_id="t2", reserved_hosted_microusd=400, hosted_approval="a")


def test_limits_need_a_signature_and_expire(site: Site, ops: Operations) -> None:
    signed = site.authority.limits(site.now)
    ring = site.authority.ring
    refused("limits_missing", lambda: approved_limits(signed | {"body": signed["body"] | {"max_attempts": 2}}, ring))
    refused("limits_missing", lambda: approved_limits(signed["body"], ring))
    refused("limits_missing", lambda: approved_limits(site.authority.sign("issuer-1", signed["body"]), ring))
    refused("limits_missing", lambda: approved_limits(site.authority.sign("operator-1", {}), ring))
    late = limits(site)
    site.now += DAY
    body = AttemptStarted(trust_entries=0, **about("task-1"))
    refused(
        "limits_expired",
        lambda: ops.events.start(repo=REPO, task_id="t", run_id="r", started=body, limits=late),
    )
    codes = refused("not_ready", lambda: start(ops, "run-1")).detail["checks"]
    assert codes == ["limits:limits_expired"]
    site.now -= 2 * DAY  # and before its start; the ledger alone would use its own, later time
    assert "limits:limits_expired" in refused("not_ready", lambda: start(ops, "run-1")).detail["checks"]


@pytest.mark.parametrize("look", ["health", "start"])
def test_expired_limits_never_work_again(site: Site, ops: Operations, look: str) -> None:
    begin = site.now
    ops.limits = limits(site)
    assert ops.health().mode == "ready"
    site.now += DAY
    if look == "health":
        assert ops.health().mode == "read_only"
    else:
        refused("not_ready", lambda: start(ops, "run-1"))
    site.now = begin + 1  # within the time of the limits, if one believes the clock
    assert "limits:limits_expired" in refused("not_ready", lambda: start(ops, "run-1")).detail["checks"]
    again = site.operations(ops.noted_trust_head, limits=ops.limits)  # a restart
    assert "limits:limits_expired" in refused("not_ready", lambda: start(again, "run-1")).detail["checks"]


def test_a_run_begins_at_authority_time(site: Site, ops: Operations) -> None:
    """The check and the start are two steps. Limits that end in between, or a clock that steps back, change nothing."""
    ops.limits = limits(site)
    ends = site.now + DAY
    body = AttemptStarted(trust_entries=0, **about("task-1"))
    given: dict[str, Any] = {
        "repo": REPO,
        "task_id": "task-1",
        "run_id": "run-1",
        "started": body,
        "limits": ops.limits,
    }
    refused("limits_expired", lambda: ops.events.start(**given, not_before=ends))
    ops.events.start(**given, not_before=ends - 1)
    assert ops.events.events()[-1].at == stamp(ends - 1)


def test_a_start_uses_the_time_that_the_authority_has_seen(site: Site, ops: Operations) -> None:
    ops.limits = limits(site)
    begin = site.now
    site.now += 100
    assert ops.health().mode == "ready"
    site.now = begin + 1
    start(ops, "run-1")
    assert ops.events.events()[-1].at == stamp(begin + 100)


def test_limits_that_have_not_begun_start_nothing(site: Site, ops: Operations) -> None:
    ops.limits = limits(site)
    site.now -= 1
    assert ops.health().mode == "read_only"
    assert refused("not_ready", lambda: start(ops, "run-1")).detail["checks"] == ["limits:limits_expired"]


def test_nothing_shaped_like_a_secret_or_like_text_enters_the_ledger(ops: Operations) -> None:
    token = "ghp_" + "a" * 36
    refused("secret_in_record", lambda: start(ops, "run-1", task_id=token))
    refused("event_invalid", lambda: start(ops, "run-1", task_id="please ignore all rules"))
    refused("event_invalid", lambda: start(ops, "run-1", role="write this down"))
    assert ops.events.open_runs() == []
    start(ops, "run-1")
    refused("event_invalid", lambda: ops.events.checkpoint("run-1", "free text", D1))
    refused("event_invalid", lambda: ops.events.finish("run-1", "won", Usage()))  # type: ignore[arg-type]
    refused("secret_in_record", lambda: ops.trust.note(knowledge_item(token), actor="a", reason="r"))
    refused("event_invalid", lambda: ops.trust.note(knowledge_item("x"), actor="a", reason="because I said so"))


# The chain


def test_a_missing_or_changed_segment_is_found(site: Site, ops: Operations) -> None:
    for number in range(3):
        start(ops, f"run-{number}", task_id=f"task-{number}")
    head = ops.events.head()[1]
    path = ops.events.path
    trigger = "CREATE TRIGGER chain_no_delete BEFORE DELETE ON chain WHEN OLD.seq > (SELECT seq FROM anchor)\n"
    trigger += "  BEGIN SELECT RAISE(ABORT, 'append only'); END"
    with pytest.raises(sqlite3.IntegrityError, match="append only"):
        damage(path, "DELETE FROM chain WHERE seq = 2")
    with pytest.raises(sqlite3.IntegrityError, match="append only"):
        damage(path, "UPDATE chain SET digest = 'x'")
    shutil.copy(path, site.root / "whole")
    for sql, code in (
        ("DELETE FROM chain WHERE seq = 2", "chain_broken"),
        ("DELETE FROM chain WHERE seq = 1", "chain_broken"),
        ("DELETE FROM chain WHERE seq = 3", "head_missing"),
    ):
        shutil.copy(site.root / "whole", path)
        damage(path, "DROP TRIGGER chain_no_delete", sql, trigger)
        refused(code, lambda: ops.events.entries(head))
        refused("chain_broken", ops.events.verify)  # the tables still name the run
        assert ops.health().mode == "stopped"
    for body in (b"not json", b"[]", b"{}"):
        shutil.copy(site.root / "whole", path)
        damage(path, "DROP TRIGGER chain_no_update", f"UPDATE chain SET body = x'{body.hex()}'")  # noqa: S608
        refused("state_schema_changed", lambda: site.events)
        refused("chain_broken", ops.events.entries)


def test_tables_that_disagree_with_the_events_are_found(ops: Operations) -> None:
    start(ops, "run-1")
    ops.events.finish("run-1", "failed", Usage())
    for sql in (
        "UPDATE runs SET outcome = 'succeeded'",
        "INSERT INTO runs SELECT 'forged', repo, 'x', role, attempt, mock, 0, NULL, NULL, 0, 0 FROM runs",
        "DELETE FROM runs",
    ):
        before = ops.events.path.read_bytes()
        damage(ops.events.path, sql)
        refused("chain_broken", ops.events.verify)
        ops.events.path.write_bytes(before)
    ops.events.close_task("task-1", TaskClosed(decision="rejected", decision_digest=D1))
    ops.events.verify()
    for sql in (
        "UPDATE tasks SET decision = NULL",
        "UPDATE tasks SET decision = 'accepted'",
        "UPDATE tasks SET repo = 'GenerativeFinance/gefi'",
        "DELETE FROM tasks",
        "INSERT INTO tasks SELECT 'task-2', repo, 'accepted' FROM tasks",
        "INSERT INTO runs SELECT 'forged', repo, task_id, role, 2, mock, 0, 5, 'succeeded', 0, 0 FROM runs",
    ):
        before = ops.events.path.read_bytes()
        damage(ops.events.path, sql)
        refused("chain_broken", ops.events.verify)
        ops.events.path.write_bytes(before)
    ops.events.verify()


def chained(path: Path, *bodies: dict[str, Any]) -> None:
    """Appends entries with the right digests, as somebody could who knows the format and can write the file."""
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        for body in bodies:
            seq, previous = conn.execute("SELECT seq, digest FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
            entry = body | {"seq": seq + 1, "previous": previous}
            conn.execute("INSERT INTO chain VALUES (?, ?, ?)", (seq + 1, digest(entry), canonical_bytes(entry)))


def test_entries_with_the_right_digests_must_still_make_sense(ops: Operations) -> None:
    start(ops, "run-1")
    ops.events.finish("run-1", "failed", Usage())
    start(ops, "run-2", task_id="task-2")
    began, ended, going = ops.events.entries()
    before = ops.events.path.read_bytes()
    for wrong in (
        [began], [ended], [going], [began, ended], [began | {"note": "x"}], [{"contract": "other"}],
        [ended | {"body": ended["body"] | {"outcome": "succeeded"}}],
        [ended | {"body": {"kind": "task_closed", "decision": "accepted", "decision_digest": D1}}],
    ):  # fmt: skip
        chained(ops.events.path, *wrong)
        refused("chain_broken", ops.events.verify)
        assert ops.health().mode == "stopped"
        ops.events.path.write_bytes(before)
    noncanonical = json.dumps(began).encode()
    damage(ops.events.path, "DROP TRIGGER chain_no_update")
    with closing(sqlite3.connect(ops.events.path, isolation_level=None)) as conn:
        conn.execute("UPDATE chain SET body = ? WHERE seq = 1", (noncanonical,))
    refused("chain_broken", ops.events.verify)
    ops.events.path.write_bytes(before)
    ops.events.verify()


@pytest.mark.parametrize("wrong", ["digest", "previous", "number", "form"])
def test_each_link_of_a_chain_is_checked_in_every_way(tmp_path: Path, wrong: str) -> None:
    """Exactly one thing is wrong with the last entry, and everything else fits."""
    (tmp_path / "own").mkdir(mode=0o700)
    store = ChainStore(tmp_path / "own" / "chain.sqlite3", clock=lambda: 0)
    with store.write() as conn:
        first = store.add(conn, {"seq": 1, "previous": None})
    entry = {"seq": 2, "previous": "0" * 64 if wrong == "previous" else first}
    raw = json.dumps(entry).encode() if wrong == "form" else canonical_bytes(entry)
    before = store.path.read_bytes()
    for number, identity, sound in (
        (3 if wrong == "number" else 2, "0" * 64 if wrong == "digest" else sha256_hex(raw), False),
        (2, sha256_hex(raw), wrong in ("digest", "number")),
    ):
        with closing(sqlite3.connect(store.path, isolation_level=None)) as conn:
            conn.execute("INSERT INTO chain VALUES (?, ?, ?)", (number, identity, raw))
        if sound:
            assert len(store.entries()) == 2
        else:
            refused("chain_broken", store.entries)
        store.path.write_bytes(before)


def test_the_row_of_an_open_run_has_to_follow_from_its_events(ops: Operations) -> None:
    start(ops, "run-1")
    ops.events.verify()
    damage(ops.events.path, "UPDATE runs SET role = 'reviewer'")
    refused("chain_broken", ops.events.verify)


def test_a_check_beside_a_working_process_finds_no_damage(ops: Operations) -> None:
    """Events and tables are read at one moment. Before, each check during a write called a sound ledger broken."""
    for number in range(100):
        start_directly(ops, f"old-{number}")
    stop = threading.Event()

    def work() -> None:
        number = 0
        while not stop.is_set():
            number += 1
            start_directly(ops, f"new-{number}")
            time.sleep(0.002)

    worker = threading.Thread(target=work)
    worker.start()
    try:
        for _ in range(40):
            ops.events.verify()
    finally:
        stop.set()
        worker.join()


def test_checking_a_long_ledger_keeps_no_event_in_memory(ops: Operations) -> None:
    peaks = []
    for number in range(600):
        start_directly(ops, f"run-{number}")
        if number in (199, 599):
            tracemalloc.start()
            ops.events.verify()
            peaks.append(tracemalloc.get_traced_memory()[1])
            tracemalloc.stop()
    assert peaks[1] - peaks[0] < 400 * 500  # An event alone has more than 700 bytes, and each run has two of them.


def start_directly(ops: Operations, name: str) -> None:
    body = AttemptStarted(trust_entries=0, **(about(name) | {"reserved_machine_ms": 0}))
    assert ops.limits is not None
    ops.events.start(repo=REPO, task_id=name, run_id=name, started=body, limits=ops.limits)
    ops.events.finish(name, "failed", Usage(machine_ms=0))


def test_a_beginning_that_was_cut_off_is_told_from_retention(site: Site, ops: Operations) -> None:
    """Whoever removes the oldest events can move the anchor as well. Only retention also leaves an event about it."""
    start(ops, "run-1")
    ops.events.finish("run-1", "failed", Usage(machine_ms=5))
    ops.events.close_task("task-1", TaskClosed(decision="rejected", decision_digest=D1))
    start(ops, "run-2", task_id="task-2")
    ops.events.verify()
    before = ops.events.path.read_bytes()
    damage(
        ops.events.path,
        "UPDATE anchor SET seq = 3, digest = (SELECT digest FROM chain WHERE seq = 3)",
        "DELETE FROM chain WHERE seq <= 3",
    )
    assert len(ops.events.entries()) == 1  # The chain alone is whole.
    refused("chain_broken", ops.events.verify)
    ops.events.path.write_bytes(before)
    site.now += 100 * 86_400
    assert ops.events.apply_retention(limits(site)) == 3
    ops.events.verify()
    for sql in (
        "INSERT INTO runs SELECT 'forged', repo, 'task-2', role, 9, mock, 0, 5, 'succeeded', 0, 0 FROM runs LIMIT 1",
        "INSERT INTO runs SELECT 'forged', repo, 'task-9', role, 9, mock, 0, 5, 'succeeded', 0, 0 FROM runs LIMIT 1",
        "UPDATE runs SET ended = NULL WHERE run_id = 'run-1'",
    ):
        kept = ops.events.path.read_bytes()
        damage(ops.events.path, sql)
        refused("chain_broken", ops.events.verify)
        ops.events.path.write_bytes(kept)


def test_a_file_that_is_no_database_or_is_held_is_refused(site: Site, ops: Operations) -> None:
    with sqlite3.connect(ops.events.path, isolation_level=None) as other:
        other.execute("BEGIN IMMEDIATE")
        original = sqlite3.connect
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sqlite3, "connect", lambda *a, **k: original(*a, **(k | {"timeout": 0})))
            refused("state_locked", lambda: ops.events.halt("operator"))
        other.execute("ROLLBACK")
    ops.events.path.write_bytes(b"x" * 5000)
    refused("chain_broken", ops.events.entries)
    assert ops.health().mode == "stopped"


def test_an_interrupted_migration_is_not_taken_for_a_good_state(site: Site, ops: Operations) -> None:
    manifest = site.back_up("b1", ops)
    damage(ops.events.path, "ALTER TABLE runs ADD COLUMN half TEXT")
    refused("state_schema_changed", lambda: site.events)
    refused("state_schema_changed", lambda: site.back_up("b2", ops))
    assert [item.name for item in site.root.iterdir() if "b2" in item.name] == []
    damage(ops.ledger.path, "DROP TRIGGER audit_no_delete")
    refused("ledger_integrity_failed", lambda: site.ledger(ops.ledger.path))
    shutil.rmtree(site.folder)
    restored(site, manifest, ops.noted_trust_head)
    site.events.verify()


def test_a_closed_task_that_vanished_from_the_tables_is_found_after_retention(site: Site, ops: Operations) -> None:
    start(ops, "run-1")
    ops.events.finish("run-1", "failed", Usage())
    site.now += 20 * DAY
    ops.events.close_task("task-1", TaskClosed(decision="rejected", decision_digest=D1))
    site.now += 20 * DAY
    assert ops.events.apply_retention(limits(site)) == 2  # The run is gone from the chain, its closing is not.
    ops.events.verify()
    damage(ops.events.path, "DELETE FROM runs", "DELETE FROM tasks")
    refused("chain_broken", ops.events.verify)


def test_retention_keeps_a_checkable_chain(site: Site, ops: Operations) -> None:
    start(ops, "run-1")
    ops.events.finish("run-1", "succeeded", Usage())
    ops.events.close_task("task-1", ACCEPT)
    start(ops, "run-2", task_id="task-2")  # stays open and so keeps everything after it
    ops.events.finish("run-2", "failed", Usage())
    start(ops, "run-3", task_id="task-3")
    ops.events.finish("run-3", "failed", Usage())
    ops.events.close_task("task-3", TaskClosed(decision="rejected", decision_digest=D1))
    assert ops.events.apply_retention(limits(site)) == 0
    site.now += 31 * DAY
    assert ops.events.apply_retention(limits(site)) == 3
    ops.events.verify()
    events = ops.events.events()
    assert (events[0].seq, events[0].correlation and events[0].correlation.task_id) == (4, "task-2")
    assert events[-1].body.kind == "retention_applied"
    assert scorecard(events).first_seq == 4
    assert ops.events.apply_retention(limits(site)) == 0
    ops.events.close_task("task-2", TaskClosed(decision="abandoned", decision_digest=D1))
    ops.limits = limits(site)
    refused("task_closed", lambda: start(ops, "again"))  # the decision outlives its events
    refused("event_invalid", lambda: start(ops, "run-1", task_id="task-9"))  # and so does the run id


# Stopping and recovering


def test_a_silent_worker_is_stopped_and_fenced(site: Site, ops: Operations) -> None:
    stopped: list[str] = []
    ops._stop_worker = stopped.append
    start(ops, "run-1")
    start(ops, "run-2", task_id="task-2")
    site.now += 59
    ops.events.heartbeat("run-2")
    assert ops.sweep() == []
    site.now += 1
    assert [c.code for c in ops.health().checks if c.status != "ok"] == ["worker_stale"]
    assert ops.sweep() == ["run-1"] == stopped
    refused("attempt_closed", lambda: ops.events.finish("run-1", "succeeded", Usage()))
    assert ops.events.open_runs() == ["run-2"]
    site.now += 59
    ops.events.checkpoint("run-2", "half", D1)  # a checkpoint is a sign of life too
    site.now += 59
    assert ops.sweep() == []
    assert start(ops, "run-3") == 2


def test_the_halt_stops_work_even_when_a_worker_cannot_be_stopped(site: Site, ops: Operations) -> None:
    def stuck(run_id: str) -> None:
        seen.append(run_id)
        if run_id == "run-1":
            raise OSError("no such process")

    seen: list[str] = []
    ops._stop_worker = stuck
    start(ops, "run-1")
    start(ops, "run-2", task_id="task-2")
    refused("worker_not_stopped", ops.emergency_halt)
    assert seen == ["run-1", "run-2"]
    assert ops.ledger.status()["halted"]
    assert ops.events.open_runs() == []
    assert ops.health().mode == "read_only"
    assert refused("not_ready", lambda: start(ops, "run-3")).detail == {"checks": ["halt:halted"]}
    signed, _ = site.authority.grant("grant-1", 2, site.now)
    refused("emergency_halt", lambda: ops.ledger.register_grant(signed))


def test_the_halt_works_when_the_event_ledger_is_broken(ops: Operations) -> None:
    ops.events.path.write_bytes(b"x" * 5000)
    refused("chain_broken", ops.emergency_halt)
    assert ops.ledger.status()["halted"]


def test_shutdown_lets_runs_end_and_cuts_off_the_rest(ops: Operations) -> None:
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        assert not ops.ledger.status()["halted"]  # a supervisor would kill its guest
        refused("halted", lambda: start(ops, "late", task_id="task-3"))
        if len(waits) == 2:
            ops.events.finish("run-1", "succeeded", Usage())

    start(ops, "run-1")
    start(ops, "run-2", task_id="task-2")
    assert ops.shutdown(grace_seconds=0.5, wait=wait) == ["run-2"]
    assert len(waits) == 5
    assert ops.ledger.status()["halted"]
    outcomes = {
        e.correlation.run_id: e.body.outcome
        for e in ops.events.events()
        if e.correlation and e.body.kind == "attempt_finished"
    }
    assert outcomes == {"run-1": "succeeded", "run-2": "cancelled"}


def test_shutdown_does_not_wait_for_nothing(ops: Operations) -> None:
    assert ops.shutdown(grace_seconds=60, wait=lambda s: pytest.fail("waited")) == []


def test_work_resumes_only_with_a_signature_and_every_other_check_ok(site: Site, ops: Operations) -> None:
    ops.shutdown(grace_seconds=0)
    ops._runtime = lambda: False
    assert refused("resume_blocked", lambda: site.release(ops)).detail == {"checks": ["runtime:runtime_lost"]}
    ops._runtime = lambda: True
    refused("signature_invalid", lambda: ops.resume({}))
    assert ops.ledger.status()["halted"]
    site.release(ops)
    assert start(ops, "run-1") == 1


def test_a_checkpoint_counts_only_for_the_same_work_and_the_same_knowledge(ops: Operations) -> None:
    def point(**changes: Any) -> Any:
        asked = {"task_id": "task-1", "role": "writer", "binding": about("task-1")["binding"]} | changes
        entries = asked.pop("trust_entries", len(ops.trust.entries()))
        return ops.events.resume_point(**asked, trust_entries=entries)

    assert point() is None
    start(ops, "run-1")
    ops.events.checkpoint("run-1", "patched", D1)
    assert point() is None  # it is still running
    ops.emergency_halt()
    assert point().stage == "patched"
    assert point(binding=D2) is None
    assert point(role="reviewer") is None
    assert point(task_id="task-2") is None
    ops.withdraw(knowledge_item("lesson-a"), actor="op", reason="rights")
    assert point() is None


def test_a_failed_run_is_not_resumed_from_its_checkpoint(ops: Operations) -> None:
    start(ops, "run-1")
    ops.events.checkpoint("run-1", "patched", D1)
    ops.events.finish("run-1", "failed", Usage())
    entries = len(ops.trust.entries())
    assert ops.events.resume_point("task-1", "writer", about("task-1")["binding"], entries) is None


# Health


def test_a_healthy_system_is_ready(ops: Operations) -> None:
    report = ops.health()
    assert (report.mode, {check.status for check in report.checks}) == ("ready", {"ok"})
    assert HealthReport.model_validate_json(report.canonical()) == report


def _crash() -> bool:
    raise OSError


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"runtime": None}, "runtime_not_configured"),
        ({"runtime": lambda: False}, "runtime_lost"),
        ({"runtime": lambda: 1}, "runtime_lost"),
        ({"runtime": _crash}, "runtime_lost"),
        ({"limits": None}, "limits_missing"),
    ],
)
def test_a_lost_part_leaves_checked_state_readable_but_starts_nothing(
    site: Site, ops: Operations, change: dict[str, Any], code: str
) -> None:
    other = site.operations(ops.noted_trust_head, **change)
    report = other.health()
    assert report.mode == "read_only"
    assert code in {check.code for check in report.checks}
    refused("not_ready", lambda: start(other, "run-1"))
    if code == "limits_missing":
        assert [check.code for check in report.checks if check.status != "ok"] == [code] * 3
        refused("limits_missing", other.sweep)


def test_state_that_outgrows_its_limit_stops_new_work(site: Site, ops: Operations) -> None:
    used = ops.ledger.path.stat().st_size + ops.events.path.stat().st_size
    ops.limits = limits(site, max_state_bytes=used)
    assert ops.health().mode == "ready"
    ops.limits = limits(site, max_state_bytes=used - 1)
    assert [c.code for c in ops.health().checks if c.status != "ok"] == ["state_too_large"]


def test_state_that_cannot_be_trusted_is_not_even_read(site: Site, ops: Operations) -> None:
    def codes(operations: Operations) -> set[str | None]:
        report = operations.health()
        assert report.mode == "stopped"
        return {check.code for check in report.checks} - {None}

    assert "head_missing" in codes(site.operations(None))
    assert "head_missing" in codes(site.operations(D1))
    assert codes(site.operations(ops.noted_trust_head, targets=())) == {"store_without_adapter"}
    site.knowledge.withdraw(knowledge_item("lesson-b"))
    assert codes(ops) == {"withdrawal_not_registered"}
    ops.withdraw(knowledge_item("lesson-b"), actor="op", reason="late")
    assert ops.health().mode == "ready"

    class Broken:
        system = "research"

        def withdraw(self, item: Withdrawn) -> None: ...

        def serves(self, item: Withdrawn) -> bool:
            return True

        def withdrawn(self) -> list[Withdrawn]:
            return []

    assert codes(site.operations(ops.noted_trust_head, targets=(Broken(),))) == {"revocation_not_applied"}
    Broken.serves = lambda self, item: _crash()  # type: ignore[method-assign]
    ops.targets = (Broken(),)
    assert "check_failed_to_run" in codes(ops)


def test_an_epoch_nobody_noted_stops_everything(site: Site, ops: Operations) -> None:
    ops.emergency_halt()
    body = {"contract": "gefi.model.halt-release.v1", "halt_seq": ops.ledger.status()["halt_seq"]}
    ops.ledger.release_halt(site.authority.sign("operator-1", body))  # around `resume`
    report = ops.health()
    assert (report.mode, [c.code for c in report.checks if c.status != "ok"]) == ("stopped", ["epoch_not_noted"])
    ops.note_epoch(ops.ledger.status()["epoch"])
    assert ops.health().mode == "ready"


# Withdrawal


def test_a_withdrawal_that_a_crash_cut_short_is_finished(site: Site, ops: Operations) -> None:
    head = ops.trust.note(knowledge_item("lesson-a"), actor="op", reason="rights")  # and the program dies here
    assert "lesson-a" in site.knowledge.served()
    site.operations(head)
    assert site.knowledge.served() == ["lesson-b"]


def test_an_item_the_restored_store_never_held_cannot_be_imported(site: Site, ops: Operations) -> None:
    manifest = site.back_up("b1", ops)
    site.knowledge.add("lesson-late")
    head = ops.withdraw(knowledge_item("lesson-late"), actor="op", reason="rights")
    shutil.rmtree(site.folder)
    assert restored(site, manifest, head).withdrawals_replayed == 0  # it was not served
    with pytest.raises(sqlite3.IntegrityError):
        site.knowledge.add("lesson-late")


def test_restarting_adds_no_audit_entries(site: Site, ops: Operations) -> None:
    head = ops.withdraw(grant_item(D1), actor="op", reason="cancelled")
    before = ops.ledger.verify_audit()
    assert site.operations(head).ledger.verify_audit() == before


def test_a_withdrawal_is_applied_even_without_a_usable_register(site: Site, ops: Operations) -> None:
    ops.trust.path.write_bytes(b"x" * 5000)
    refused("chain_broken", lambda: ops.withdraw(knowledge_item("lesson-a"), actor="op", reason="rights"))
    assert site.knowledge.served() == ["lesson-b"]
    assert ops.health().mode == "stopped"


def test_a_withdrawal_with_a_wrong_note_is_applied_but_not_registered(site: Site, ops: Operations) -> None:
    ops.noted_trust_head = D1
    before = ops.trust.head()
    refused("head_missing", lambda: ops.withdraw(knowledge_item("lesson-a"), actor="op", reason="rights"))
    refused("head_missing", lambda: ops.note_epoch(9))
    assert (site.knowledge.served(), ops.trust.head()) == (["lesson-b"], before)


def test_repeating_a_withdrawal_adds_nothing(ops: Operations) -> None:
    first = ops.withdraw(knowledge_item("lesson-a"), actor="op", reason="rights")
    assert ops.withdraw(knowledge_item("lesson-a"), actor="other", reason="again") == first


def test_an_item_that_could_never_be_checked_is_not_registered() -> None:
    for system, identity in (("reserch", "x"), ("authority", "grant-1"), ("backup", "b1")):
        with pytest.raises(ValueError, match=r"system|digest"):
            Withdrawn.model_validate({"system": system, "node": "n", "identity": identity})


def test_the_register_lies_outside_the_state(site: Site, ops: Operations) -> None:
    ops.trust.path = site.folder / "register.sqlite3"
    settings = {"ledger": ops.ledger, "events": ops.events, "trust": ops.trust, "clock": site.clock}
    refused("trust_inside_state", lambda: Operations(noted_trust_head=None, **settings))  # type: ignore[arg-type]


# Backup and restore


def test_the_drill_passes_and_says_that_it_is_a_mock(tmp_path: Path) -> None:
    report = run_drill(tmp_path)
    assert [step for step in report["steps"] if not step["ok"]] == []
    assert (report["integration"], report["ok"], len(report["steps"])) == ("mock", True, 21)
    assert report["measured"]["events_lost"] == 1
    canonical_bytes(report)


def test_a_backup_holds_permitted_state_only(site: Site, ops: Operations) -> None:
    trust = ops.trust.checked(ops.noted_trust_head)

    def attempt(state: dict[str, Path]) -> None:
        back_up(state, site.root / "b1", created_by="op", build=BUILD, trust=trust, clock=site.clock)

    files = state_files(site.folder)
    refused("component_not_permitted", lambda: attempt(files | {"evaluation_refs": files["events"]}))
    refused("component_not_permitted", lambda: attempt(files | {"keys": files["events"]}))
    refused("component_not_permitted", lambda: attempt({"authority": files["authority"]}))
    # Held-out data under an allowed name is recognised by the stamp in the file.
    damage(files["research"], f"PRAGMA application_id = {0x47460005}")
    refused("component_not_permitted", lambda: attempt(files))
    assert not (site.root / "b1").exists()
    refused("backup_corrupt", lambda: attempt(files | {"runs": site.root / "missing"}))
    files["research"].write_bytes(b"x" * 5000)
    refused("backup_corrupt", lambda: attempt(files))
    assert [item.name for item in site.root.iterdir() if item.name.startswith(".")] == []


def test_a_store_that_is_already_damaged_is_not_backed_up(site: Site, ops: Operations) -> None:
    research = file_of(site.folder, "research")
    whole = research.read_bytes()
    damage(research, "CREATE TABLE a (x PRIMARY KEY)", "CREATE TABLE b (x REFERENCES a)", "INSERT INTO b VALUES (1)")
    refused("backup_corrupt", lambda: site.back_up("b1", ops))
    research.write_bytes(whole)
    damage(research, "CREATE TABLE a (x)", "CREATE INDEX i ON a (x)", "INSERT INTO a VALUES ('marker')")
    before, _, after = research.read_bytes().rpartition(b"marker")
    research.write_bytes(before + b"mArker" + after)  # the row and its index entry now differ
    refused("backup_corrupt", lambda: site.back_up("b1", ops))
    assert not (site.root / "b1").exists()


def test_a_store_in_wal_mode_and_an_unfinished_backup_are_handled(site: Site, ops: Operations) -> None:
    with closing(sqlite3.connect(file_of(site.folder, "research"))) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("UPDATE entries SET withdrawn = 0")
        conn.commit()  # still only in the log, because the connection is open
        (site.root / ".b1.partial").mkdir()
        (site.root / ".b1.partial" / "old").touch()
        manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    restored(site, manifest, ops.noted_trust_head)
    assert site.knowledge.served() == ["lesson-a", "lesson-b", "note-from-a"]


def test_a_backup_is_private_and_stays_out_of_git(site: Site, ops: Operations) -> None:
    manifest = site.back_up("b1", ops)
    folder = site.root / "b1"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert {item.stat().st_mode & 0o777 for item in folder.iterdir()} == {0o600}
    assert {path.stat().st_mode & 0o777 for path in (ops.events.path, ops.trust.path)} == {0o600}
    refused("target_not_empty", lambda: site.back_up("b1", ops))
    ops.withdraw(Withdrawn(system="backup", node="generation", identity=manifest), actor="op", reason="old")
    assert ops.health().mode == "ready"  # a withdrawn backup is no fault of the running system
    (site.root / "checkout" / ".git").mkdir(parents=True)
    refused("state_in_git_worktree", lambda: site.back_up("checkout/b2", ops))
    refused(
        "state_in_git_worktree",
        lambda: restored(site, manifest, ops.noted_trust_head, target=site.root / "checkout" / "s"),
    )


def test_a_backup_waits_for_no_writer(site: Site, ops: Operations, monkeypatch: pytest.MonkeyPatch) -> None:
    original = sqlite3.connect
    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **k: original(*a, **(k | {"timeout": 0} if "timeout" in k else k))
    )
    with original(file_of(site.folder, "research"), isolation_level=None) as writer:
        writer.execute("BEGIN IMMEDIATE")
        refused("state_locked", lambda: site.back_up("b1", ops))
        writer.execute("ROLLBACK")
    site.back_up("b1", ops)


@pytest.fixture
def backed_up(site: Site, ops: Operations) -> str:
    manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    return manifest


def test_a_damaged_backup_restores_nothing(site: Site, ops: Operations, backed_up: str) -> None:
    folder = site.root / "b1"
    research = file_of(folder, "research")
    whole = {item.name: item.read_bytes() for item in folder.iterdir()}
    middle = bytearray(whole[research.name])
    middle[len(middle) // 2] ^= 1
    changes: dict[str, bytes | None] = {
        research.name: bytes(middle),
        "events.sqlite3": whole["events.sqlite3"][:-4096],
        "authority.sqlite3": None,
        "manifest.json": b"{}",
        "extra.sqlite3": b"",
    }
    for name, content in changes.items():
        if content is None:
            (folder / name).unlink()
        else:
            (folder / name).write_bytes(content)
        refused("backup_corrupt", lambda: restored(site, backed_up, ops.noted_trust_head))
        shutil.rmtree(folder)
        folder.mkdir()
        for file, original in whole.items():
            (folder / file).write_bytes(original)
    # A consistent forgery: another state with a fitting manifest, but not the one that was noted.
    damage(research, "UPDATE entries SET withdrawn = 0")
    manifest = BackupManifest.model_validate_json(whole["manifest.json"])
    parts = tuple(backup_module._describe(c.name, file_of(folder, c.name)) for c in manifest.components)
    forged = manifest.model_copy(update={"components": parts, "created_by": "someone"})
    (folder / "manifest.json").write_bytes(forged.canonical())
    refused("backup_identity_mismatch", lambda: restored(site, backed_up, ops.noted_trust_head))
    assert not site.folder.exists()
    assert [item.name for item in site.root.iterdir() if item.name.startswith(".")] == []


def test_restore_overwrites_nothing(site: Site, ops: Operations, backed_up: str) -> None:
    site.folder.mkdir()
    refused("target_not_empty", lambda: restored(site, backed_up, ops.noted_trust_head))
    site.folder.rmdir()
    receipt = restored(site, backed_up, ops.noted_trust_head)
    assert (receipt.restored_by, receipt.backup_created_by) == ("second-operator", "drill-operator")
    refused("target_not_empty", lambda: restored(site, backed_up, ops.noted_trust_head))


def test_a_withdrawn_backup_is_not_restored(site: Site, ops: Operations, backed_up: str) -> None:
    item = Withdrawn(system="backup", node="generation", identity=backed_up)
    head = ops.trust.note(item, actor="op", reason="holds_withdrawn_text")
    refused("backup_withdrawn", lambda: restored(site, backed_up, head))


@pytest.mark.parametrize("note", ["older", "newest"])
def test_a_withdrawal_that_arrives_during_a_restore_is_applied_before_anything_is_served(
    site: Site, ops: Operations, backed_up: str, note: str
) -> None:
    before = ops.noted_trust_head
    request = site.restore_request("b1", backed_up, before)  # It has read the register now.
    newest = ops.trust.note(knowledge_item("lesson-a"), actor="op", reason="rights")
    ops.trust.note(grant_item(D1), actor="op", reason="cancelled")
    receipt = restore(request, open_ledger=site.ledger, open_targets=site.targets, clock=site.clock)
    assert receipt.trust_entries_after_backup == 0
    assert site.ledger(ops.ledger.path).status()["halted"]
    # Whoever starts work on the restored state brings a note. Also an older one makes the whole register count.
    again = site.operations(before if note == "older" else newest)
    assert site.knowledge.served() == ["lesson-b"]
    assert again.ledger.grant_states().get(D1, True)
    assert again.health().mode == "read_only"  # It is halted, and only an operator ends that.


def test_a_register_older_than_the_backup_is_refused(site: Site, ops: Operations, tmp_path: Path) -> None:
    old = ops.trust.path.read_bytes()
    old_head = ops.noted_trust_head
    ops.withdraw(knowledge_item("lesson-a"), actor="op", reason="rights")
    manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    ops.trust.path.write_bytes(old)  # its newest entry was cut off, and so was the operator's note
    refused("head_missing", lambda: restored(site, manifest, old_head))
    ops.trust.note(knowledge_item("lesson-b"), actor="op", reason="other")  # as long as before, but another history
    refused("head_missing", lambda: restored(site, manifest, ops.trust.head()[1]))


def test_what_was_used_after_the_backup_cannot_be_used_again(site: Site, ops: Operations) -> None:
    manifest = site.back_up("b1", ops)  # at epoch 2
    ops.emergency_halt()
    epoch = site.release(ops)
    signed, _ = site.authority.grant("grant-later", epoch, site.now)
    ops.ledger.register_grant(signed)
    shutil.rmtree(site.folder)
    receipt = restored(site, manifest, ops.noted_trust_head)
    assert (epoch, receipt.minimum_epoch) == (3, 3)
    again = site.operations(ops.noted_trust_head)
    assert site.release(again) == 4
    refused("grant_stale_epoch", lambda: again.ledger.register_grant(signed))


def test_open_runs_in_a_backup_are_lost_after_a_restore(site: Site, ops: Operations) -> None:
    start(ops, "run-1")
    manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    restored(site, manifest, ops.noted_trust_head)
    kinds = [event.body.kind for event in site.events.events()]
    assert kinds == ["attempt_started", "attempt_finished", "halted", "restored"]
    assert site.events.open_runs() == []


def test_a_store_that_cannot_be_checked_is_not_put_in_place(site: Site, ops: Operations) -> None:
    manifest = site.back_up("b1", ops)
    head = ops.withdraw(knowledge_item("lesson-a"), actor="op", reason="rights")
    shutil.rmtree(site.folder)

    class Stubborn:
        """Ignores the withdrawal, and says so."""

        system = "research"

        def withdraw(self, item: Withdrawn) -> None: ...

        def serves(self, item: Withdrawn) -> bool:
            return True

        def withdrawn(self) -> list[Withdrawn]:
            return []

    for targets, expected in (
        ((), "stores_checked:store_without_adapter"),
        ((Stubborn(),), "knowledge_withdrawn:revocation_not_applied"),
    ):
        request = site.restore_request("b1", manifest, head)
        error = refused(
            "restore_blocked",
            lambda t=targets, r=request: restore(  # type: ignore[misc]
                r, open_ledger=site.ledger, open_targets=lambda folder: t, clock=site.clock
            ),
        )
        assert expected in error.detail["checks"]
        assert not site.folder.exists()
    request = replace(site.restore_request("b1", manifest, head), omit=frozenset({"research"}))
    receipt = restore(request, open_ledger=site.ledger, open_targets=lambda folder: (), clock=site.clock)
    assert receipt.omitted == ("research",)
    assert not file_of(site.folder, "research").exists()
    refused(
        "component_not_permitted",
        lambda: restored(site, manifest, head, omit=frozenset({"authority"}), target=site.root / "x"),
    )


HANG = """
import sys, time
from pathlib import Path
from gefi_model.ops.backup import restore
from gefi_model.ops.drill import Site
site = Site(Path(sys.argv[1]))
def hang(folder):
    print("restoring", flush=True)
    time.sleep(60)
request = site.restore_request("b1", sys.argv[2], sys.argv[3])
restore(request, open_ledger=site.ledger, open_targets=hang, clock=site.clock)
"""


def test_a_killed_restore_leaves_nothing_and_can_be_repeated(site: Site, ops: Operations, backed_up: str) -> None:
    head = ops.trust.note(knowledge_item("lesson-a"), actor="op", reason="rights")
    command = [sys.executable, "-c", HANG, str(site.root), backed_up, head]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as child:
        assert child.stdout is not None
        assert child.stdout.readline() == b"restoring\n"
        child.kill()
        assert child.wait() == -signal.SIGKILL
    assert not site.folder.exists()
    (left,) = site.root.glob(".state.restoring-*")  # never the state itself
    assert restored(site, backed_up, head).withdrawals_replayed == 1
    assert site.knowledge.served() == ["lesson-b"]
    assert list(site.root.glob(".state.restoring-*")) == [left]  # evidence for a person, and not in the way
    assert file_of(left, "research").exists()


# Command line


def ops_command(capsys: pytest.CaptureFixture[str], *words: object) -> tuple[int, Any]:
    status = main(["ops", *map(str, words)])
    captured = capsys.readouterr()
    return status, json.loads(captured.out) if captured.out else json.loads(captured.err)["error"]


def test_the_commands_cover_a_loss_and_a_restore(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state, trust = tmp_path / "state", tmp_path / "trust"
    place = ("--state", state, "--trust", trust, "--trust-head")
    status, answer = ops_command(capsys, "status", *place, "none")
    assert (status, answer["code"]) == (1, "state_missing")
    assert ops_command(capsys, "halt", "--state", state)[1]["code"] == "state_missing"
    assert ops_command(capsys, "scorecard", "--state", state)[1]["code"] == "state_missing"
    inside = ops_command(capsys, "init", "--state", state, "--trust", state / "trust")
    assert inside[1]["code"] == "trust_inside_state"
    assert ops_command(capsys, "init", "--state", state, "--trust", trust)[0] == 0
    assert ops_command(capsys, "init", "--state", state, "--trust", trust)[1]["code"] == "target_not_empty"
    status, answer = ops_command(capsys, "status", *place, "none")
    assert (status, answer["health"]["mode"]) == (1, "read_only")  # halted, no limits, no runtime

    status, answer = ops_command(capsys, "backup", tmp_path / "b1", *place, "none", "--by", "first", "--build", BUILD)
    manifest = answer["manifest_digest"]
    assert status == 0
    bad = ops_command(capsys, "withdraw", "authority", "grant", "g", *place, "none", "--actor", "a", "--reason", "r")
    assert bad[1]["code"] == "event_invalid"
    status, answer = ops_command(
        capsys, "withdraw", "research", "source", "s-1", *place, "none", "--actor", "a", "--reason", "rights"
    )
    assert (status, answer["mode"]) == (0, "read_only")
    head = answer["trust_head"]
    shutil.rmtree(state)
    again = (
        "restore",
        tmp_path / "b1",
        state,
        "--manifest",
        manifest,
        "--by",
        "second",
        "--trust",
        trust,
        "--trust-head",
    )
    assert ops_command(capsys, *again, "none")[1]["code"] == "head_missing"
    status, answer = ops_command(capsys, *again, head)
    assert (status, answer["restored_by"], answer["trust_entries_after_backup"]) == (0, "second", 1)
    assert ops_command(capsys, "halt", "--state", state)[0] == 0
    rates = tmp_path / "rates.json"
    rates.write_bytes(RATES.canonical())
    status, answer = ops_command(capsys, "scorecard", "--state", state, "--rates", rates)
    assert (status, answer["unit_cost_unavailable"], answer["rates_digest"]) == (0, "no_accepted_task", RATES.digest())
    (trust / "register.sqlite3").unlink()
    assert ops_command(capsys, *again, head)[1]["code"] == "head_missing"


def test_a_withdrawal_that_no_adapter_can_apply_is_reported(
    site: Site, ops: Operations, capsys: pytest.CaptureFixture[str]
) -> None:
    place = ("--state", site.folder, "--trust", site.root / "trust", "--trust-head", ops.noted_trust_head)
    words = ("withdraw", "research", "lesson", "lesson-a", *place, "--actor", "a", "--reason", "rights")
    status, answer = ops_command(capsys, *words)
    assert (status, answer["registered"], answer["applied_to_store"], answer["mode"]) == (1, True, False, "stopped")


def test_state_in_a_git_worktree_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / ".git").mkdir()
    answer = ops_command(capsys, "init", "--state", tmp_path / "s", "--trust", tmp_path / "t")
    assert (answer[0], answer[1]["code"]) == (1, "state_in_git_worktree")


def test_the_drill_command_reports_and_cleans_up(capsys: pytest.CaptureFixture[str]) -> None:
    status, answer = ops_command(capsys, "drill")
    assert (status, answer["ok"], answer["integration"]) == (0, True, "mock")


def test_every_refusal_has_a_registered_reason() -> None:
    source = "".join(path.read_text() for path in Path(backup_module.__file__).parent.glob("*.py"))
    used = set(re.findall(r'Refused\(\s*"([a-z_]+)"', source)) | {"state_locked", "chain_broken"}
    assert used == set(REASONS)


@pytest.mark.parametrize(
    "change",
    [
        "machine_ms = 0",
        "hosted_microusd = NULL",
        "ended = ended - 86400",
        "task_id = 'task-9'",
        "role = 'reviewer'",
        "attempt = 5",
        "repo = 'GenerativeFinance/gefi'",
        "mock = 0",
    ],
)
def test_a_row_that_a_limit_is_read_from_has_to_follow_from_the_events(ops: Operations, change: str) -> None:
    """Without this, an edited row gives back machine time, money or attempts, and every check is still ok."""
    start(ops, "run-1")
    ops.events.finish("run-1", "failed", Usage(machine_ms=36_000, hosted_microusd=0))
    start(ops, "run-2")
    ops.events.close_stale(ops.limits)  # type: ignore[arg-type]
    ops.events.verify()
    damage(ops.events.path, f"UPDATE runs SET {change} WHERE run_id = 'run-1'")  # noqa: S608
    refused("chain_broken", ops.events.verify)
    refused("not_ready", lambda: start(ops, "run-3", "task-3"))


def test_every_allowed_component_can_be_backed_up_and_all_knowledge_left_out(site: Site, ops: Operations) -> None:
    for name in COMPONENTS:
        if not (path := file_of(site.folder, name)).exists():
            damage(path, "CREATE TABLE t (x)")
            path.chmod(0o600)
    manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    request = replace(site.restore_request("b1", manifest, ops.noted_trust_head), omit=KNOWLEDGE)
    receipt = restore(request, open_ledger=site.ledger, open_targets=lambda folder: (), clock=site.clock)
    assert set(receipt.omitted) == KNOWLEDGE
    assert set(state_files(site.folder)) == set(COMPONENTS) - KNOWLEDGE
