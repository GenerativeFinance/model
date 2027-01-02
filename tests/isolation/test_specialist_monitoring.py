"""Synthetic regressions for shadow detection, authority and durable decision identity."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from itertools import chain, islice
from pathlib import Path

import pytest
from isolation.monitoring_cases import (
    HORIZON,
    WINDOW,
    Harness,
    batch,
    reliability_policy,
    rows,
    source,
    template,
    temporal_rows,
)
from isolation.world import KEYS, NOW

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.ops.common import Refused
from gefi_model.ops.monitoring import ShadowMonitor
from gefi_model.ops.monitoring_records import MonitorPolicy, MonitorReport, Observation, Source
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


def test_half_window_break_surfaces_when_the_pooled_histogram_stays_normal(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=reliability_policy())
    monitor = h.monitor()
    for i in range(2):
        h.world.now = at(i)
        batch(monitor, chain.from_iterable(temporal_rows(h.store.feed, i, structural_break=bool(i))))
        report = monitor.evaluate(at(i)).report
        assert metric(report, "regime_shift") == 0
        assert metric(report, "feature_shift") == 0
        assert metric(report, "regime_transition") == 10_000 * i
        assert metric(report, "brier") == 100
        assert report.verdict == ("degraded" if i else "healthy")
        assert report.alert is bool(i)
    assert report.cohorts[0].reliability is not None
    assert report.cohorts[0].reliability.status == "healthy"


def test_reliability_distinguishes_volume_label_arrival_and_abstention(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=reliability_policy())
    monitor = h.monitor()
    h.world.now = at(0)
    batch(monitor, chain.from_iterable(temporal_rows(h.store.feed, 0, count=24)))
    coverage = monitor.evaluate(at(0)).report
    assert metric(coverage, "arrival_shortfall") == 7600
    assert metric(coverage, "label_shortfall") == 0
    assert coverage.cohorts[0].reliability is not None
    assert coverage.cohorts[0].reliability.status == "unknown"

    h.world.now = at(1)
    batch(monitor, chain.from_iterable(temporal_rows(h.store.feed, 1, abstain=24)))
    abstention = monitor.evaluate(at(1)).report
    assert metric(abstention, "missing") == 0
    assert metric(abstention, "coverage_shortfall") == 2400
    assert metric(abstention, "label_shortfall") == 0
    assert metric(abstention, "abstention") == 2400
    assert abstention.cohorts[0].reliability is not None
    assert abstention.cohorts[0].reliability.abstained == 24
    assert abstention.cohorts[0].reliability.labelled == 100
    assert abstention.cohorts[0].reliability.status == "unknown"


def test_revised_labels_restage_forecast_quality_without_overwriting_old_receipts(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=reliability_policy())
    monitor = h.monitor()
    h.world.now = at(0)
    data = tuple(temporal_rows(h.store.feed, 0))
    monitor.append(row for row, _ in data)
    pending = monitor.evaluate(at(0))
    assert metric(pending.report, "label_shortfall") == 10_000
    assert metric(pending.report, "brier") is None
    assert pending.report.cohorts[0].reliability is not None
    assert pending.report.cohorts[0].reliability.status == "unknown"

    h.world.now += 3
    labels = tuple(label for _, label in data)
    assert monitor.append(labels) == len(data)
    original = monitor.evaluate(at(0))
    assert metric(original.report, "brier") == 100
    assert original.report.proposal == "independent_review_required"

    h.world.now += 1
    revision = source("revised-economy", at=h.world.now)
    revised = (
        label.model_copy(update={
            "revision": 2, "released_at": h.world.now, "source": revision,
            "observed": not label.observed,
        }) for label in labels
    )  # fmt: skip
    assert monitor.append(revised) == len(data)
    corrected = monitor.evaluate(at(0))
    assert metric(corrected.report, "brier") == 8100
    assert metric(corrected.report, "calibration") == 9000
    assert corrected.report.cohorts[0].reliability is not None
    assert corrected.report.cohorts[0].reliability.status == "degraded"
    assert len({pending.receipt_sha256, original.receipt_sha256, corrected.receipt_sha256}) == 3
    restarted = h.monitor(store=h.reopened(h.head()))
    replay = restarted.evaluate(at(0))
    assert not replay.newly_recorded
    assert replay.receipt_sha256 == corrected.receipt_sha256
    assert replay.report == corrected.report


def test_minority_quality_can_deteriorate_without_an_aggregate_forecast_breach(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=reliability_policy(minority=12))
    monitor = h.monitor()
    h.world.now = at(0)
    data = temporal_rows(h.store.feed, 0, minority=12, minority_error=True)
    batch(monitor, chain.from_iterable(data))
    report = monitor.evaluate(at(0)).report
    assert metric(report, "error") == 1200
    assert metric(report, "false_positive", cohort=1) == 10_000
    assert metric(report, "brier", cohort=1) == 8100
    aggregate, minority = report.cohorts
    assert aggregate.reliability is not None
    assert aggregate.reliability.status == "healthy"
    assert minority.reliability is not None
    assert minority.reliability.status == "degraded"
    assert report.verdict == "degraded"


def test_permitted_but_stale_evidence_withholds_a_healthy_verdict(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=reliability_policy())
    monitor = h.monitor()
    h.world.now = at(0)
    first, *rest = temporal_rows(h.store.feed, 0)
    forecast, label = first
    soon = forecast.model_copy(update={"features": source("near-expiry", until=h.world.now + 1)})
    batch(monitor, chain((soon, label), chain.from_iterable(rest)))
    assert monitor.evaluate(at(0)).report.verdict == "healthy"
    h.world.now += 1
    report = monitor.evaluate(at(0)).report
    assert metric(report, "stale_evidence") == 100
    assert metric(report, "brier") == 100
    assert report.cohorts[0].reliability is not None
    assert report.cohorts[0].reliability.status == "unknown"
    assert report.verdict == "unknown"


def test_missing_feature_bins_cannot_be_scored_as_reliable_predictions(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=reliability_policy())
    monitor = h.monitor()
    h.world.now = at(0)
    batch(
        monitor,
        chain.from_iterable(
            (row.model_copy(update={"feature_bin": None}), label) for row, label in temporal_rows(h.store.feed, 0)
        ),
    )
    report = monitor.evaluate(at(0)).report
    cohort = report.cohorts[0]
    assert cohort.reliability is not None
    assert (cohort.scored, cohort.reliability.labelled, cohort.reliability.abstained) == (0, 100, 0)
    assert cohort.reliability.status == "unknown"
    assert metric(report, "brier") is None


def test_half_window_transition_with_one_empty_half_is_unknown(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=reliability_policy(expected=50))
    monitor = h.monitor()
    h.world.now = at(0)
    batch(monitor, chain.from_iterable(islice(temporal_rows(h.store.feed, 0), 50)))
    report = monitor.evaluate(at(0)).report
    assert metric(report, "regime_shift") == 0
    assert metric(report, "regime_transition") is None
    assert (report.verdict, report.proposal) == ("unknown", "abstain")


def test_legacy_policy_identity_omits_the_optional_controls() -> None:
    policy = template(minority=True)
    legacy = policy.model_dump(
        mode="json",
        exclude={
            "qualification": True,
            "cohorts": {"__all__": {"reliability", "operational"}},
            "feed": {"prediction_policy_sha256"},
        },
    )
    assert MonitorPolicy.model_validate_json(canonical_bytes(legacy)).to_wire() == legacy
    assert policy.identity() == digest(legacy)
    assert policy.identity() == "f112ea2a5534cb56b0f1f11aa8789dbf4faed92f4c86799ecb83f91b4901399b"
    assert reliability_policy().identity() != template().identity()
