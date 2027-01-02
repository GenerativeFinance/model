"""Immutable inputs, approvals and redacted outputs of financial shadow monitoring."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Digest, GitSha, Identifier, Integration, Model, inconsistent, require_unique

Time = Annotated[int, Field(ge=0, le=4_102_444_800)]
Bps = Annotated[int, Field(ge=0, le=10_000)]
Count = Annotated[int, Field(ge=0, le=100_000)]
Cost = Annotated[int, Field(ge=0, le=1_000_000_000)]
Bin = Annotated[int, Field(ge=0, lt=32)]
MAX_WINDOW_ROWS = 100_000


class Feed(Model):
    tenant: Identifier
    specialist: Identifier
    model_version: Identifier
    model_sha256: Digest
    product_revision: GitSha
    features_sha256: Digest
    detector_sha256: Digest
    target_sha256: Digest
    horizon_seconds: Annotated[int, Field(ge=1, le=366 * 86400)]
    prediction_policy_sha256: Digest | None = None

    def identity(self) -> str:
        return digest(self.to_wire())

    def to_wire(self) -> dict[str, Any]:
        wire = super().to_wire()
        if self.prediction_policy_sha256 is None:
            del wire["prediction_policy_sha256"]
        return wire


class Source(Model):
    data_sha256: Digest
    release_sha256: Digest
    available_at: Time
    expires_at: Time

    @model_validator(mode="after")
    def _time(self) -> Self:
        if self.available_at >= self.expires_at:
            raise inconsistent("evidence availability must precede expiry")
        return self


class RunTelemetry(Model):
    """Host-observed call results. A missing review is distinct from a reviewed clean answer."""

    outcome: Literal["answered", "abstained", "failed"]
    elapsed_ms: Annotated[int, Field(ge=0, le=86_400_000)]
    peak_memory_kib: Annotated[int, Field(ge=0, le=2**31 - 1)]
    unsupported_claim: bool | None
    evidence: Source

    @model_validator(mode="after")
    def _review(self) -> Self:
        if self.outcome != "answered" and self.unsupported_claim is not None:
            raise inconsistent("only returned answers can have claim reviews")
        return self


class Forecast(Model):
    format: Literal["gefi.model.monitor-forecast.v1"] = "gefi.model.monitor-forecast.v1"
    feed_sha256: Digest
    id: Identifier
    asset: Identifier
    region: Identifier
    regime: Identifier
    predicted_at: Time
    matures_at: Time
    probability_bps: Bps | None
    feature_bin: Bin | None
    cost_microusd: Cost | None
    features: Source
    telemetry: RunTelemetry | None = None

    @model_validator(mode="after")
    def _time(self) -> Self:
        if (
            self.matures_at <= self.predicted_at
            or not self.features.available_at <= self.predicted_at < self.features.expires_at
        ):
            raise inconsistent("forecast requires a future maturity and current feature evidence")
        if self.telemetry is not None and (
            self.telemetry.evidence.available_at < self.predicted_at
            or (self.telemetry.outcome == "answered") != (self.probability_bps is not None)
        ):
            raise inconsistent("call telemetry requires a matching outcome and receipt time")
        return self

    def to_wire(self) -> dict[str, Any]:
        wire = super().to_wire()
        if self.telemetry is None:
            del wire["telemetry"]
        return wire


class Outcome(Model):
    format: Literal["gefi.model.monitor-outcome.v1"] = "gefi.model.monitor-outcome.v1"
    feed_sha256: Digest
    prediction: Identifier
    revision: Annotated[int, Field(ge=1, le=100_000)]
    released_at: Time
    observed: bool
    source: Source

    @model_validator(mode="after")
    def _time(self) -> Self:
        if not self.released_at <= self.source.available_at < self.source.expires_at:
            raise inconsistent("outcome evidence cannot arrive before the release")
        return self


Observation = Forecast | Outcome


class Thresholds(Model):
    missing_bps: Bps
    coverage_shortfall_bps: Bps
    out_of_distribution_bps: Bps
    feature_shift_bps: Bps
    regime_shift_bps: Bps
    error_bps: Bps
    calibration_bps: Bps
    false_positive_bps: Bps
    stale_bps: Bps
    cost_microusd: Cost


class RegimeWeight(Model):
    regime: Identifier
    weight_bps: Bps


class ReliabilityLimits(Model):
    expected_forecasts: Annotated[int, Field(ge=1, le=MAX_WINDOW_ROWS)]
    minimum_per_half: Annotated[int, Field(ge=1, le=MAX_WINDOW_ROWS // 2)]
    arrival_shortfall_bps: Bps
    label_shortfall_bps: Bps
    abstention_bps: Bps
    brier_bps: Bps
    regime_transition_bps: Bps


class OperationalLimits(Model):
    telemetry_shortfall_bps: Bps
    latency_ms: Annotated[int, Field(ge=0, le=86_400_000)]
    slow_calls_bps: Bps
    peak_memory_kib: Annotated[int, Field(ge=0, le=2**31 - 1)]
    failed_calls_bps: Bps
    abstained_calls_bps: Bps
    unsupported_claims_bps: Bps
    review_shortfall_bps: Bps
    minimum_reviewed: Annotated[int, Field(ge=1, le=MAX_WINDOW_ROWS)]


class Cohort(Model):
    name: Identifier
    asset: Identifier | None = None
    region: Identifier | None = None
    regime: Identifier | None = None
    minimum_forecasts: Annotated[int, Field(ge=1, le=MAX_WINDOW_ROWS)]
    minimum_labels: Annotated[int, Field(ge=1, le=MAX_WINDOW_ROWS)]
    minimum_negatives: Annotated[int, Field(ge=1, le=MAX_WINDOW_ROWS)]
    feature_reference: Annotated[tuple[Bps, ...], Field(min_length=1, max_length=32)]
    regime_reference: Annotated[tuple[RegimeWeight, ...], Field(min_length=1, max_length=32)]
    limits: Thresholds
    reliability: ReliabilityLimits | None = None
    operational: OperationalLimits | None = None

    @model_validator(mode="after")
    def _distribution(self) -> Self:
        require_unique((item.regime for item in self.regime_reference), "regime")
        if sum(self.feature_reference) != 10_000 or sum(r.weight_bps for r in self.regime_reference) != 10_000:
            raise inconsistent("reference distributions must each total 10,000 basis points")
        return self


class MonitorPolicy(Model):
    format: Literal["gefi.model.monitor-policy.v1"] = "gefi.model.monitor-policy.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    feed: Feed
    reference_sha256: Digest
    issued_at: Time
    expires_at: Time
    anchor: Time
    window_seconds: Annotated[int, Field(ge=1, le=366 * 86400)]
    label_delay_seconds: Annotated[int, Field(ge=0, le=30 * 86400)]
    cooldown_seconds: Annotated[int, Field(ge=1, le=30 * 86400)]
    classifier_cutoff_bps: Bps
    cohorts: Annotated[tuple[Cohort, ...], Field(min_length=1, max_length=16)]
    qualification: Source | None = None

    @model_validator(mode="after")
    def _policy(self) -> Self:
        require_unique((c.name for c in self.cohorts), "cohort")
        aggregate = self.cohorts[0]
        if (
            self.issued_at >= self.expires_at
            or aggregate.name != "all"
            or any((aggregate.asset, aggregate.region, aggregate.regime))
        ):
            raise inconsistent("policy needs a validity window and an unfiltered first cohort")
        selectors = tuple((cohort.asset, cohort.region, cohort.regime) for cohort in self.cohorts)
        if len(set(selectors)) != len(selectors):
            raise inconsistent("cohort selectors must be distinct")
        if (self.qualification is None and any(c.operational is not None for c in self.cohorts)) or (
            self.qualification is not None and aggregate.operational is None
        ):
            raise inconsistent("the aggregate operational policy and qualification pin must be supplied together")
        if self.qualification is not None and self.feed.prediction_policy_sha256 is None:
            raise inconsistent("operational monitoring requires the producing policy revision")
        return self

    def identity(self) -> str:
        return digest(self.to_wire())

    def to_wire(self) -> dict[str, Any]:
        wire = super().to_wire()
        # Preserve the signature and grant identity of policies issued without this opt-in.
        if self.feed.prediction_policy_sha256 is None:
            del wire["feed"]["prediction_policy_sha256"]
        if self.qualification is None:
            del wire["qualification"]
        for cohort in wire["cohorts"]:
            if cohort["reliability"] is None:
                del cohort["reliability"]
            if cohort["operational"] is None:
                del cohort["operational"]
        return wire


class Fallback(Model):
    format: Literal["gefi.model.monitor-fallback.v1"] = "gefi.model.monitor-fallback.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    feed_sha256: Digest
    route_sha256: Digest
    verification: Source
    reviewed_at: Time


class Finding(Model):
    name: Identifier
    value: int | None
    limit: int
    samples: Count
    status: Literal["within_limit", "breach", "unknown"]


class ForecastReliability(Model):
    labelled: Count
    abstained: Count
    status: Literal["healthy", "degraded", "unknown"]


class CohortReport(Model):
    name: Identifier
    forecasts: Count
    pending: Count
    eligible: Count
    scored: Count
    findings: tuple[Finding, ...]
    reliability: ForecastReliability | None = None


QualificationStatus = Literal["current", "unavailable", "expired", "withdrawn"]


class AffectedCohort(Model):
    cohort: Identifier
    breached: tuple[Identifier, ...]
    unknown: tuple[Identifier, ...]


class Investigation(Model):
    status: Literal["suspended", "review_required"]
    affected: tuple[AffectedCohort, ...]
    task: Literal["investigate_evidence_and_operations", "request_independent_reinstatement_review"]
    requires_independent_review: Literal[True] = True


class MonitorReport(Model):
    """Aggregates and identities only. A successful shadow report has no power to change routing."""

    format: Literal["gefi.model.monitor-report.v1"] = "gefi.model.monitor-report.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    feed_sha256: Digest
    policy_sha256: Digest
    input_sha256: Digest
    evaluation_floor: Time
    window_start: Time
    window_end: Time
    verdict: Literal["healthy", "degraded", "unknown"]
    cohorts: tuple[CohortReport, ...]
    proposal: Literal["none", "abstain", "verified_simpler_route", "independent_review_required"]
    fallback_sha256: Digest | None
    alert: bool
    alert_at: Time | None
    qualifies: Literal["nothing"] = "nothing"
    qualification: QualificationStatus | None = None
    investigation: Investigation | None = None

    def to_wire(self) -> dict[str, Any]:
        wire = super().to_wire()
        if self.qualification is None:
            del wire["qualification"]
        if self.investigation is None:
            del wire["investigation"]
        for cohort in wire["cohorts"]:
            if cohort["reliability"] is None:
                del cohort["reliability"]
        return wire
