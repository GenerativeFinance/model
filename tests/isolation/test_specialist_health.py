"""Rehearse operational suspension and authority checks on invented telemetry."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from itertools import chain
from pathlib import Path

import pytest
from isolation.monitoring_cases import Harness, batch, operational_policy, reported_calls, rows
from isolation.test_specialist_monitoring import at, metric
from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.ops.monitoring_records import Forecast, MonitorPolicy, RunTelemetry, Source
from gefi_model.ops.monitoring_store import MonitorError
from gefi_model.policy.common import Denied


def test_call_health_separates_paid_failures_from_reviewed_answers(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=operational_policy(minority=True))
    monitor = h.monitor(qualification_current=lambda policy, _: policy.identity() == h.policy.identity())
    h.world.now = at(0)
    batch(monitor, chain.from_iterable(reported_calls(h.store.feed, 0, count=100, minority=12, damaged=True)))
    decision = monitor.evaluate(at(0))
    report = decision.report
    assert (report.qualification, report.verdict, report.proposal) == ("current", "degraded", "abstain")
    assert report.integration.value == "mock"
    assert report.qualifies == "nothing"
    assert metric(report, "error") == 0
    assert metric(report, "slow_calls") == 1200
    assert metric(report, "slow_calls", cohort=1) == 10_000
    assert metric(report, "peak_memory_kib") == 8192
    assert metric(report, "failed_calls", cohort=1) == 2500
    assert metric(report, "abstained_calls", cohort=1) == 2500
    assert metric(report, "unsupported_claims", cohort=1) == 10_000
    assert metric(report, "cost_microusd", cohort=1) == 10
    assert report.cohorts[1].forecasts == 12
    assert report.cohorts[1].scored == 6
    assert report.investigation is not None
    assert report.investigation.status == "suspended"
    assert report.investigation.requires_independent_review
    assert report.investigation.affected[1].cohort == "minority"
    assert "unsupported_claims" in report.investigation.affected[1].breached
    wire = canonical_bytes(report.to_wire())
    assert b"event-0-" not in wire
    assert b"probability_bps" not in wire
    assert b'unsupported_claim"' not in wire


@pytest.mark.parametrize("telemetry", ["missing", "unreviewed", "stale"])
def test_absent_or_stale_monitoring_inputs_cannot_mark_health_clean(tmp_path: Path, telemetry: str) -> None:
    h = Harness.create(tmp_path, policy=operational_policy())
    monitor = h.monitor(qualification_current=lambda *_: True)
    h.world.now = at(0)
    for prediction, label in reported_calls(h.store.feed, 0):
        run = prediction.telemetry
        assert run is not None
        if telemetry == "unreviewed":
            run = run.model_copy(update={"unsupported_claim": None})
        elif telemetry == "stale":
            run = run.model_copy(update={"evidence": run.evidence.model_copy(update={"expires_at": at(0)})})
        observation = prediction.model_copy(update={"telemetry": None if telemetry == "missing" else run})
        assert monitor.append((observation, label)) == 2
    report = monitor.evaluate(at(0)).report
    assert report.verdict == "degraded"
    assert report.proposal == "abstain"
    assert report.investigation is not None
    assert report.investigation.status == "suspended"
    assert metric(report, "unsupported_claims") is None
    assert metric(report, "telemetry_shortfall") == (0 if telemetry == "unreviewed" else 10_000)
    assert metric(report, "review_shortfall") == (10_000 if telemetry == "unreviewed" else None)


@pytest.mark.parametrize("problem", ["unavailable", "withdrawn", "expired"])
def test_replay_rechecks_exact_qualification_and_suppresses_fallback(tmp_path: Path, problem: str) -> None:
    h = Harness.create(tmp_path, policy=operational_policy(until=at(0) + 1), fallback=True)
    allowed = accepted = True

    def rights(source: Source) -> bool:
        return allowed or source != h.policy.qualification

    def current(policy: MonitorPolicy, clock: int) -> bool:
        assert policy.identity() == h.policy.identity()
        assert clock == h.world.now
        return accepted

    monitor = h.monitor(allowed=rights, qualification_current=current)
    h.world.now = at(0)
    batch(monitor, chain.from_iterable(reported_calls(h.store.feed, 0)))
    initial = monitor.evaluate(at(0))
    assert (initial.report.qualification, initial.report.verdict, initial.report.proposal) == (
        "current",
        "healthy",
        "none",
    )
    saved = h.head()
    if problem == "expired":
        h.world.now += 1
    else:
        allowed = problem != "withdrawn"
        accepted = False
    reopened = h.monitor(store=h.reopened(saved), allowed=rights, qualification_current=current)
    latest = reopened.evaluate(at(0))
    assert latest.report.qualification == problem
    assert (latest.report.verdict, latest.report.proposal, latest.report.fallback_sha256) == (
        "degraded",
        "abstain",
        None,
    )
    assert latest.report.alert
    assert latest.receipt_sha256 != initial.receipt_sha256
    assert latest.report.input_sha256 == initial.report.input_sha256
    assert not reopened.evaluate(at(0)).newly_recorded
    if problem != "expired":
        allowed = accepted = True
        recovered = reopened.evaluate(at(0))
        assert recovered.report.proposal == "independent_review_required"
        assert recovered.report.investigation is not None
        assert recovered.report.investigation.status == "review_required"
        assert not recovered.report.alert
        assert recovered.receipt_sha256 != initial.receipt_sha256
        assert not reopened.evaluate(at(0)).newly_recorded


def test_replaying_legacy_healthy_window_cannot_clear_a_current_hold(tmp_path: Path) -> None:
    h = Harness.create(tmp_path)
    monitor = h.monitor()
    initial = None
    for window in (0, 1):
        h.world.now = at(window)
        batch(monitor, chain.from_iterable(rows(h.store.feed, window, shock=window == 1)))
        decision = monitor.evaluate(at(window))
        if window == 0:
            initial = decision
    assert initial is not None
    assert initial.report.proposal == "none"
    replay = monitor.evaluate(at(0))
    assert replay.report.proposal == "independent_review_required"
    assert replay.report.input_sha256 == initial.report.input_sha256
    assert "qualification" not in replay.report.to_wire()
    assert "investigation" not in replay.report.to_wire()
    assert initial.report.proposal == "none"
    assert monitor.evaluate(at(0)).receipt_sha256 == replay.receipt_sha256
    assert not monitor.evaluate(at(0)).newly_recorded


def test_interrupted_qualification_publication_and_concurrent_recovery(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=operational_policy(until=at(0) + 1))
    writer = h.monitor()
    h.world.now = at(0)
    batch(writer, chain.from_iterable(reported_calls(h.store.feed, 0)))
    saved = h.head()

    def crosses_deadline(_policy: MonitorPolicy, clock: int) -> bool:
        h.world.now = clock + 1
        return True

    with pytest.raises(Denied, match="authority_expired_during_decision"):
        h.monitor(qualification_current=crosses_deadline).evaluate(at(0))
    assert h.head() == saved
    first, second = (h.monitor(store=h.reopened(saved), qualification_current=lambda *_: True) for _ in range(2))
    with ThreadPoolExecutor(2) as threads:
        decisions = tuple(threads.map(lambda monitor: monitor.evaluate(at(0)), (first, second)))
    assert sum(decision.newly_recorded for decision in decisions) == 1
    assert decisions[0].receipt_sha256 == decisions[1].receipt_sha256
    assert all(decision.report.qualification == "expired" and decision.report.alert for decision in decisions)
    with sqlite3.connect(h.store.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM decisions WHERE alert_at IS NOT NULL").fetchone() == (1,)


def test_telemetry_ingestion_and_cached_read_require_its_own_current_rights(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=operational_policy())
    prediction, label = next(reported_calls(h.store.feed, 0))
    telemetry = prediction.telemetry
    assert telemetry is not None
    monitor = h.monitor(qualification_current=lambda *_: True)
    h.world.now = prediction.predicted_at
    with pytest.raises(MonitorError, match="monitor_future_evidence"):
        monitor.append((prediction,))
    h.world.now = at(0)
    denied = h.monitor(allowed=lambda source: source != telemetry.evidence, qualification_current=lambda *_: True)
    with pytest.raises(Denied, match="research_use_denied"):
        denied.append((prediction, label))
    batch(monitor, chain.from_iterable(reported_calls(h.store.feed, 0)))
    assert monitor.evaluate(at(0)).report.verdict == "healthy"
    saved = h.head()
    with pytest.raises(Denied, match="research_use_denied"):
        denied.evaluate(at(0))
    assert h.head() == saved


def test_typed_call_telemetry_cannot_change_observation_meaning() -> None:
    policy = operational_policy()
    prediction, _ = next(reported_calls(policy.feed.identity(), 0))
    wire = prediction.to_wire()
    assert prediction.telemetry is not None
    with pytest.raises(ValidationError, match="only returned answers"):
        RunTelemetry.model_validate({**prediction.telemetry.to_wire(), "outcome": "failed"})
    with pytest.raises(ValidationError, match="matching outcome"):
        Forecast.model_validate({**wire, "probability_bps": None})
    with pytest.raises(ValidationError, match="must be supplied together"):
        MonitorPolicy.model_validate_json(canonical_bytes({**policy.to_wire(), "qualification": None}))
    policy_wire = policy.to_wire()
    del policy_wire["feed"]["prediction_policy_sha256"]
    with pytest.raises(ValidationError, match="producing policy revision"):
        MonitorPolicy.model_validate_json(canonical_bytes(policy_wire))
    prior, _ = next(rows(policy.feed.identity(), 0))
    assert "telemetry" not in prior.to_wire()
    assert Forecast.model_validate(prior.to_wire()) == prior


def test_observation_cannot_move_across_prediction_policy_revisions(tmp_path: Path) -> None:
    h = Harness.create(tmp_path, policy=operational_policy())
    different = h.policy.feed.model_copy(update={"prediction_policy_sha256": digest("different policy")})
    row, outcome = next(reported_calls(different.identity(), 0))
    h.world.now = at(0)
    monitor = h.monitor(qualification_current=lambda *_: True)
    saved = h.head()
    with pytest.raises(MonitorError, match="monitor_feed_mismatch"):
        monitor.append((row, outcome))
    assert h.head() == saved
