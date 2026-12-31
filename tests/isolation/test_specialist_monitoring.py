"""Synthetic regressions for shadow detection, authority and durable decision identity."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from itertools import chain
from pathlib import Path

import pytest
from isolation.monitoring_cases import HORIZON, WINDOW, Harness, batch, rows, source
from isolation.world import KEYS, NOW

from gefi_model.ops.common import Refused
from gefi_model.ops.monitoring import ShadowMonitor
from gefi_model.ops.monitoring_records import MonitorReport, Observation, Source
from gefi_model.ops.monitoring_store import MonitorError, MonitorStore
from gefi_model.policy.common import Denied
from gefi_model.policy.signing import Keyring


def at(index: int) -> int:
    return NOW + (index + 1) * WINDOW


def metric(report: MonitorReport, name: str, cohort: int = 0) -> int | None:
    return next(finding.value for finding in report.cohorts[cohort].findings if finding.name == name)


def test_abrupt_break_cooldown_and_recovery_require_separate_review(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, fallback=True)
    monitor = h.monitor()
    for i in range(4):
        h.world.now = at(i)
        batch(monitor, chain.from_iterable(rows(h.store.feed, i, shock=i in (1, 2))))
        report = monitor.evaluate(at(i)).report
        if i in (1, 2):
            assert report.verdict == "degraded"
            assert report.proposal == "verified_simpler_route"
            assert report.alert is (i == 1)
            assert metric(report, "feature_shift") == 10_000
            assert metric(report, "regime_shift") == 10_000
            assert metric(report, "out_of_distribution") == 10_000
            assert metric(report, "cost_microusd") == 80
        else:
            assert report.verdict == "healthy"
            assert report.proposal == ("none" if i == 0 else "independent_review_required")
    assert report.integration.value == "mock"
    assert report.qualifies == "nothing"


def test_gradual_and_minority_error_can_be_seen_separately(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, minority=True)
    monitor = h.monitor()
    for i, wrong in enumerate((0, 5, 15, 25)):
        h.world.now = at(i)
        data = rows(h.store.feed, i, count=100, minority=10, wrong=wrong, minority_only=i == 1)
        batch(monitor, chain.from_iterable(data))
        report = monitor.evaluate(at(i)).report
        assert metric(report, "error") == (wrong + (10 if i == 1 else 0)) * 100
        if i == 1:
            assert metric(report, "error", cohort=1) == 10_000
            assert metric(report, "false_positive", cohort=1) == 10_000
        assert report.verdict == ("degraded" if i in (1, 3) else "healthy")
        if i in (1, 3):
            assert report.proposal == "abstain"


def test_pending_and_corrected_labels_keep_historical_receipts(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    h.world.now = NOW + WINDOW
    data = tuple(rows(h.store.feed, 0))
    late = tuple(
        p.model_copy(update={"predicted_at": h.world.now - 1, "matures_at": h.world.now - 1 + HORIZON}) for p, _ in data
    )
    assert monitor.append(late) == len(data)
    initial = monitor.evaluate(at(0))
    assert initial.report.verdict == "unknown"
    assert (initial.report.cohorts[0].pending, initial.report.cohorts[0].scored) == (20, 0)
    assert metric(initial.report, "calibration") is None
    h.world.now += 30
    outage = monitor.evaluate(at(0))
    assert (outage.report.verdict, outage.report.proposal) == ("degraded", "abstain")
    assert metric(outage.report, "coverage_shortfall") == 10_000
    release = h.world.now
    mature = tuple(
        label.model_copy(update={"released_at": release, "source": source("late", at=release)}) for _, label in data
    )
    assert monitor.append(mature) == len(mature)
    scored = monitor.evaluate(at(0))
    assert scored.report.verdict == "healthy"
    assert metric(scored.report, "calibration") == 1000
    h.world.now += 1
    revised = tuple(
        item.model_copy(
            update={
                "revision": 3,
                "released_at": h.world.now,
                "observed": not item.observed,
                "source": source("revised", at=h.world.now),
            }
        )
        for item in mature
    )
    assert monitor.append(revised) == len(revised)
    corrected = monitor.evaluate(at(0))
    assert metric(corrected.report, "error") == 10_000
    assert metric(corrected.report, "calibration") == 9000
    assert corrected.receipt_sha256 != scored.receipt_sha256
    assert not corrected.report.alert
    assert monitor.append(mature) == 0
    assert not monitor.evaluate(at(0)).newly_recorded
    with pytest.raises(MonitorError, match="monitor_stale_revision"):
        monitor.append((revised[0].model_copy(update={"revision": 2}),))
    assert len({initial.receipt_sha256, outage.receipt_sha256, scored.receipt_sha256, corrected.receipt_sha256}) == 4


def test_stale_evidence_and_unavailable_sources_fail_closed(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, fallback=True)
    monitor = h.monitor()
    h.world.now = at(0)
    data = tuple(rows(h.store.feed, 0))
    for forecast, label in data:
        monitor.append((forecast.model_copy(update={"features": source("expires", until=h.world.now + 1)}), label))
    clean = monitor.evaluate(at(0))
    assert clean.report.verdict == "healthy"
    h.world.now += 1
    stale = monitor.evaluate(at(0))
    assert metric(stale.report, "stale_evidence") == 10_000
    assert stale.report.proposal == "verified_simpler_route"
    h.world.now = NOW + 600
    expired = monitor.evaluate(at(0))
    assert expired.report.proposal == "abstain"
    assert expired.report.alert
    assert not monitor.evaluate(at(0)).newly_recorded
    head = h.head()
    denied = h.monitor(allowed=lambda item: item != source("expires", until=at(0) + 1))
    with pytest.raises(Denied, match="research_use_denied"):
        denied.evaluate(at(0))
    assert h.head() == head


def test_restart_duplicate_batches_and_competing_monitors_share_one_alert(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    h.world.now = at(0)
    observations: tuple[Observation, ...] = tuple(item for pair in rows(h.store.feed, 0, shock=True) for item in pair)
    assert monitor.append(observations) == 40
    saved = h.head()
    first = h.monitor(store=h.reopened(saved))
    second = h.monitor(store=h.reopened(saved))
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first.evaluate, at(0))
        b = pool.submit(second.evaluate, at(0))
        decisions = (a.result(), b.result())
    assert sum(result.newly_recorded for result in decisions) == 1
    assert decisions[0].receipt_sha256 == decisions[1].receipt_sha256
    assert decisions[0].report.alert
    saved = h.head()
    same = h.monitor(store=h.reopened(saved))
    assert same.append(observations) == 0
    assert not same.evaluate(at(0)).newly_recorded
    h.store.verify(saved)
    h.world.ledger.verify_audit()


def test_interrupted_batch_missing_checkpoint_and_conflicting_replay(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    h.world.now = at(0)
    (forecast, label), *_ = tuple(rows(h.store.feed, 0))
    origin = h.head()
    with pytest.raises(MonitorError, match="monitor_horizon_mismatch"):
        monitor.append((forecast, forecast.model_copy(update={"id": "bad", "matures_at": NOW + 99})))
    assert h.head() == origin
    assert monitor.append((forecast, label)) == 2
    with pytest.raises(MonitorError, match="monitor_conflicting_observation"):
        monitor.append((label.model_copy(update={"observed": not label.observed}),))
    with pytest.raises(MonitorError, match="monitor_checkpoint_required"):
        MonitorStore(h.store.path, clock=lambda: h.world.now, feed=h.store.feed, expected_head=None)


def test_backed_up_monitor_cannot_replay_after_revocation_or_clock_rollback(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    backup = tmp_path / "old.sqlite3"
    shutil.copyfile(h.store.path, backup)
    backup.chmod(0o600)
    h.world.now = at(0)
    monitor.append(chain.from_iterable(rows(h.store.feed, 0, shock=True)))
    monitor.evaluate(at(0))
    with pytest.raises(Refused, match="head_missing"):
        MonitorStore(backup, clock=lambda: h.world.now, feed=h.store.feed, expected_head=h.head())
    before = h.world.ledger.audit_checkpoint()
    h.world.revoke(h.grant)
    h.world.open()
    restarted = h.monitor(store=h.reopened(h.head()), checkpoint=before)
    with pytest.raises(Denied, match="grant_revoked"):
        restarted.evaluate(at(0))
    h.world.now -= 1
    with pytest.raises(Denied, match="clock_moved_backwards"):
        restarted.evaluate(at(0))


def test_revocation_during_scan_suppresses_unpublished_receipt(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    h.world.now = at(0)
    h.monitor().append(chain.from_iterable(rows(h.store.feed, 0, shock=True)))
    before = h.head()
    revoked = False

    def revoke_during_scan(_: Source) -> bool:
        nonlocal revoked
        if not revoked:
            h.world.revoke(h.grant)
            revoked = True
        return True

    with pytest.raises(Denied, match="grant_revoked"):
        h.monitor(allowed=revoke_during_scan).evaluate(at(0))
    assert revoked
    assert h.head() == before


def test_policy_requires_operator_signature_and_bound_scope(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    with pytest.raises(Denied, match="signer_role_denied"):
        ShadowMonitor(
            h.store,
            ledger=h.world.ledger,
            audit_checkpoint=h.world.ledger.audit_checkpoint(),
            caller=h.world.caller,
            grant=h.grant,
            approval=h.world.signed("k-reviewer", h.policy.to_wire()),
            keyring=Keyring(KEYS),
            evidence_allowed=lambda _: True,
        )
    changed = h.policy.model_copy(update={"classifier_cutoff_bps": 8000})
    wrong = ShadowMonitor(
        h.store,
        ledger=h.world.ledger,
        audit_checkpoint=h.world.ledger.audit_checkpoint(),
        caller=h.world.caller,
        grant=h.grant,
        approval=h.world.signed("k-operator", changed.to_wire()),
        keyring=Keyring(KEYS),
        evidence_allowed=lambda _: True,
    )
    with pytest.raises(Denied, match="operation_denied"):
        wrong.evaluate(at(0))


def test_replacing_storage_while_a_monitor_is_open_cannot_repeat_an_alert(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    previous = tmp_path / "earlier.sqlite3"
    shutil.copyfile(h.store.path, previous)
    h.world.now = at(0)
    monitor.append(chain.from_iterable(rows(h.store.feed, 0, shock=True)))
    assert monitor.evaluate(at(0)).report.alert
    shutil.copyfile(previous, h.store.path)
    with pytest.raises(MonitorError, match="monitor_checkpoint_missing"):
        monitor.evaluate(at(0))


def test_historical_authority_restore_fails_current_checkpoint(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    old = tmp_path / "earlier-authority.sqlite3"
    shutil.copyfile(h.world.path, old)
    h.world.now = at(0)
    h.world.revoke(h.grant)
    current = h.world.ledger.audit_checkpoint()
    revoked = h.monitor(checkpoint=current)
    shutil.copyfile(old, h.world.path)
    with pytest.raises(Denied, match="ledger_integrity_failed"):
        h.monitor(checkpoint=current)
    with pytest.raises(Denied, match="ledger_integrity_failed"):
        revoked.evaluate(at(0))


def test_missing_features_and_costs_do_not_produce_a_normal_verdict(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    h.world.now = at(0)
    damaged = (
        (row.model_copy(update={"feature_bin": None, "cost_microusd": None}), label)
        for row, label in rows(h.store.feed, 0)
    )
    monitor.append(chain.from_iterable(damaged))
    report = monitor.evaluate(at(0)).report
    assert (report.verdict, report.proposal) == ("degraded", "abstain")
    assert metric(report, "missing") == 10_000
    assert metric(report, "feature_shift") is None
    assert metric(report, "cost_microusd") is None


def test_evaluation_floor_is_captured_after_observation_writer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    h.world.now = at(0)
    data = tuple(rows(h.store.feed, 0))
    monitor.append(row for row, _ in data)
    original_write = h.store.write
    delivered = False

    @contextmanager
    def waiting_for_writer() -> Iterator[sqlite3.Connection]:
        nonlocal delivered
        if not delivered:
            delivered = True
            h.world.now += 1
            monitor.append(label for _, label in data)
        with original_write() as conn:
            yield conn

    monkeypatch.setattr(h.store, "write", waiting_for_writer)
    decision = monitor.evaluate(at(0))
    assert decision.report.evaluation_floor == h.world.now
    assert decision.report.verdict == "healthy"
    assert decision.report.cohorts[0].scored == len(data)
