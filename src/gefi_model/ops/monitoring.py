"""Financial monitoring in shadow mode. No routing changes, notifications or use of live models."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from typing import Literal

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts import Capability
from gefi_model.ops.monitoring_metrics import Metrics
from gefi_model.ops.monitoring_records import (
    MAX_WINDOW_ROWS,
    CohortReport,
    Fallback,
    Forecast,
    MonitorPolicy,
    MonitorReport,
    Observation,
    Source,
)
from gefi_model.ops.monitoring_store import MAX_BATCH, MonitorError, MonitorStore, require
from gefi_model.policy.broker import Caller
from gefi_model.policy.common import Denied, has_secret
from gefi_model.policy.ledger import AuditCheckpoint, Ledger
from gefi_model.policy.signing import Keyring

SCOPE_PATH = "policy/.financial-shadow-monitor"
MAX_SOURCES = 4096
EvidenceAccess = Callable[[Source], bool]
Verdict = Literal["healthy", "degraded", "unknown"]
Proposal = Literal["none", "abstain", "verified_simpler_route", "independent_review_required"]


@dataclass(frozen=True)
class Decision:
    receipt_sha256: str
    report: MonitorReport
    newly_recorded: bool


@dataclass(frozen=True)
class _Snapshot:
    identity: str
    cohorts: tuple[CohortReport, ...]
    sources: frozenset[Source]
    verdict: Verdict


class ShadowMonitor:
    def __init__(
        self,
        store: MonitorStore,
        *,
        ledger: Ledger,
        audit_checkpoint: AuditCheckpoint,
        caller: Caller,
        grant: str,
        approval: object,
        keyring: Keyring,
        evidence_allowed: EvidenceAccess,
        fallback: object | None = None,
    ) -> None:
        require(audit_checkpoint.head is not None, "monitor_authority_checkpoint_required")
        ledger.verify_audit(audit_checkpoint.head, minimum_time=audit_checkpoint.last_time)
        self._audit_checkpoint = audit_checkpoint
        _, body = keyring.verify(approval, "operator")
        try:
            self._policy = MonitorPolicy.model_validate_json(canonical_bytes(body))
        except ValidationError:
            raise MonitorError("monitor_policy_invalid") from None
        require(not has_secret(canonical_bytes(body)), "monitor_secret_in_record")
        self.feed_sha256 = self._policy.feed.identity()
        self.policy_sha256 = self._policy.identity()
        require(self.feed_sha256 == store.feed, "monitor_feed_mismatch")
        self._store, self._ledger, self._caller, self._grant = store, ledger, caller, grant
        self._evidence_allowed = evidence_allowed
        self._fallback: Fallback | None = None
        self._fallback_reviewer: str | None = None
        if fallback is not None:
            reviewer, value = keyring.verify(fallback, "reviewer")
            try:
                reviewed = Fallback.model_validate_json(canonical_bytes(value))
            except ValidationError:
                raise MonitorError("monitor_fallback_invalid") from None
            require(
                reviewer.casefold() != caller.principal.id.casefold()
                and reviewed.feed_sha256 == self.feed_sha256
                and reviewed.verification.available_at <= reviewed.reviewed_at < reviewed.verification.expires_at
                and reviewed.route_sha256 != self._policy.feed.model_sha256,
                "monitor_fallback_invalid",
            )
            self._fallback = reviewed
            self._fallback_reviewer = reviewer

    @contextmanager
    def _permit(self, operation: str) -> Iterator[int]:
        with self._ledger.decision(operation, actor=self._caller.principal.id) as tx:
            anchor = self._audit_checkpoint
            if (
                tx.now < anchor.last_time
                or tx.conn.execute("SELECT 1 FROM audit WHERE digest = ?", (anchor.head,)).fetchone() is None
            ):
                raise Denied("ledger_integrity_failed")
            grant = tx.live_grant(self._grant)
            if (
                (grant.principal, grant.session) != (self._caller.principal, self._caller.session)
                or grant.repo != "GenerativeFinance/gefi"
                or grant.base_sha != self._policy.feed.product_revision
                or grant.task_digest != self.policy_sha256
                or grant.capabilities != (Capability.REPO_READ,)
                or grant.read_paths != (SCOPE_PATH,)
            ):
                raise Denied("operation_denied")
            if self._fallback_reviewer is not None and self._fallback_reviewer not in grant.reviewers:
                raise Denied("reviewer_not_authorized")
            if tx.now < self._policy.issued_at:
                raise Denied("approval_required")
            tx.limit_until(self._policy.expires_at, "approval_expired")
            tx.resource = "financial_shadow_monitor"
            tx.binds = self.policy_sha256
            yield tx.now

    def append(self, observations: Iterable[Observation]) -> int:
        """Atomically ingest one bounded batch. Identical event revisions keep the original receipt time."""
        rows = tuple(islice(observations, MAX_BATCH + 1))
        require(len(rows) <= MAX_BATCH, "monitor_batch_budget")
        sources = {item.features if isinstance(item, Forecast) else item.source for item in rows}
        with self._store.write() as conn, self._permit("monitor_ingest") as now:
            require(all(source.available_at <= now for source in sources), "monitor_future_evidence")
            self._check_sources(sources)
            return self._store.add_batch(conn, rows, now, self._policy.feed.horizon_seconds)

    def evaluate(self, end: int) -> Decision:
        """Evaluate a closed calendar window. Corrections can create a new receipt, never edit an old one."""
        policy = self._policy
        start = end - policy.window_seconds if type(end) is int else -1
        require(
            start >= policy.anchor and (start - policy.anchor) % policy.window_seconds == 0, "monitor_window_invalid"
        )
        with self._store.write() as conn:
            # Take the authority time after preceding observation commits and before reading this snapshot.
            with self._permit("monitor_read") as floor:
                require(end <= floor, "monitor_window_open")
            snapshot = self._scan(conn, start, end, floor)
            with self._permit("monitor_decide") as now:
                self._check_sources(snapshot.sources)
                require(
                    all(not floor < source.expires_at <= now for source in snapshot.sources),
                    "monitor_source_expired_during_scan",
                )
                fallback = self._route(now) if snapshot.verdict == "degraded" else None
                key = digest([self.policy_sha256, end, snapshot.identity, fallback])
                prior = self._store.decision(conn, key)
                if prior is not None:
                    return Decision(*prior, newly_recorded=False)
                return self._record(conn, key, snapshot, start, end, floor, now, fallback)

    def _check_sources(self, sources: Iterable[Source]) -> None:
        if any(not self._evidence_allowed(source) for source in sources):
            raise Denied("research_use_denied")

    def _route(self, now: int) -> str | None:
        fallback = self._fallback
        if (
            fallback is not None
            and fallback.reviewed_at <= now < fallback.verification.expires_at
            and self._evidence_allowed(fallback.verification)
        ):
            return fallback.route_sha256
        return None

    def _scan(self, conn: sqlite3.Connection, start: int, end: int, now: int) -> _Snapshot:
        metrics = tuple(Metrics(c) for c in self._policy.cohorts)
        midpoint = start + (end - start + 1) // 2
        observed = hashlib.sha256()
        sources: set[Source] = set()
        for number, (p_id, forecast, o_id, label) in enumerate(self._store.window(conn, start, end, now), 1):
            require(number <= MAX_WINDOW_ROWS, "monitor_window_budget")
            eligible = forecast.matures_at + self._policy.label_delay_seconds <= now
            feature_stale = forecast.features.expires_at <= now
            label_source = label.source if eligible and label is not None else None
            label_stale = label_source is not None and label_source.expires_at <= now
            for source in (forecast.features, label_source):
                if source is not None and source not in sources:
                    require(len(sources) < MAX_SOURCES, "monitor_source_budget")
                    self._check_sources((source,))
                    sources.add(source)
            observed.update(bytes.fromhex(p_id))
            observed.update(bytes((eligible, feature_stale, label_stale, eligible and o_id is not None)))
            if eligible and o_id is not None:
                observed.update(bytes.fromhex(o_id))
            for cohort in metrics:
                if cohort.includes(forecast):
                    cohort.add(
                        forecast,
                        label,
                        eligible=eligible,
                        feature_stale=feature_stale,
                        label_stale=label_stale,
                        classifier_cutoff=self._policy.classifier_cutoff_bps,
                        latter_half=forecast.predicted_at >= midpoint,
                    )
        reports = tuple(metric.report() for metric in metrics)
        states = {finding.status for report in reports for finding in report.findings}
        unknown = "unknown" in states or any(
            report.reliability is not None and report.reliability.status == "unknown" for report in reports
        )
        verdict: Verdict = "degraded" if "breach" in states else "unknown" if unknown else "healthy"
        return _Snapshot(observed.hexdigest(), reports, frozenset(sources), verdict)

    def _record(
        self,
        conn: sqlite3.Connection,
        key: str,
        snapshot: _Snapshot,
        start: int,
        end: int,
        floor: int,
        now: int,
        fallback: str | None,
    ) -> Decision:
        proposal: Proposal = "none"
        alert = False
        if snapshot.verdict == "degraded":
            proposal = "verified_simpler_route" if fallback is not None else "abstain"
            last = conn.execute("SELECT max(alert_at) FROM decisions").fetchone()[0]
            alert = last is None or now - last >= self._policy.cooldown_seconds
        elif snapshot.verdict == "unknown":
            proposal = "abstain"
        elif conn.execute("SELECT 1 FROM decisions WHERE degraded = 1 LIMIT 1").fetchone():
            proposal = "independent_review_required"
        report = MonitorReport(
            feed_sha256=self.feed_sha256,
            policy_sha256=self.policy_sha256,
            input_sha256=snapshot.identity,
            evaluation_floor=floor,
            window_start=start,
            window_end=end,
            verdict=snapshot.verdict,
            cohorts=snapshot.cohorts,
            proposal=proposal,
            fallback_sha256=fallback,
            alert=alert,
            alert_at=now if alert else None,
        )
        return Decision(self._store.record_decision(conn, key, report), report, newly_recorded=True)
