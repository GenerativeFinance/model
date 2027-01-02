"""One-pass statistics over a bounded financial shadow window."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from gefi_model.ops.monitoring_records import (
    Cohort,
    CohortReport,
    Finding,
    Forecast,
    ForecastReliability,
    OperationalLimits,
    Outcome,
    ReliabilityLimits,
    RunTelemetry,
)


def _ceil(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def _finding(name: str, numerator: int, samples: int, minimum: int, limit: int, *, scale: int = 1) -> Finding:
    if samples < minimum:
        return Finding(name=name, value=None, limit=limit, samples=samples, status="unknown")
    value = _ceil(numerator, samples * scale)
    return Finding(
        name=name, value=value, limit=limit, samples=samples, status="breach" if value > limit else "within_limit"
    )


@dataclass
class OperationalMetrics:
    limits: OperationalLimits
    measured: int = 0
    slow: int = 0
    peak_memory: int = 0
    failed: int = 0
    abstained: int = 0
    answered: int = 0
    reviewed: int = 0
    unsupported: int = 0

    def add(self, call: RunTelemetry) -> None:
        self.measured += 1
        self.slow += call.elapsed_ms > self.limits.latency_ms
        self.peak_memory = max(self.peak_memory, call.peak_memory_kib)
        self.failed += call.outcome == "failed"
        self.abstained += call.outcome == "abstained"
        self.answered += call.outcome == "answered"
        self.reviewed += call.unsupported_claim is not None
        self.unsupported += call.unsupported_claim is True

    def findings(self, forecasts: int, minimum: int) -> tuple[Finding, ...]:
        limits = self.limits
        peak_memory = self.peak_memory if self.measured >= minimum else None
        return (
            _finding(
                "telemetry_shortfall",
                10_000 * (forecasts - self.measured),
                forecasts,
                minimum,
                limits.telemetry_shortfall_bps,
            ),
            _finding("slow_calls", 10_000 * self.slow, self.measured, minimum, limits.slow_calls_bps),
            Finding(
                name="peak_memory_kib",
                value=peak_memory,
                samples=self.measured,
                limit=limits.peak_memory_kib,
                status="unknown"
                if peak_memory is None
                else "breach"
                if peak_memory > limits.peak_memory_kib
                else "within_limit",
            ),
            _finding("failed_calls", 10_000 * self.failed, self.measured, minimum, limits.failed_calls_bps),
            _finding("abstained_calls", 10_000 * self.abstained, self.measured, minimum, limits.abstained_calls_bps),
            _finding(
                "review_shortfall",
                10_000 * (self.answered - self.reviewed),
                self.answered,
                limits.minimum_reviewed,
                limits.review_shortfall_bps,
            ),
            _finding(
                "unsupported_claims",
                10_000 * self.unsupported,
                self.reviewed,
                limits.minimum_reviewed,
                limits.unsupported_claims_bps,
            ),
        )


@dataclass
class Metrics:
    cohort: Cohort
    forecasts: int = 0
    missing: int = 0
    stale: int = 0
    eligible: int = 0
    scored: int = 0
    errors: int = 0
    negatives: int = 0
    false_positives: int = 0
    costs: int = 0
    cost_sum: int = 0
    labelled: int = 0
    abstained: int = 0
    brier_sum: int = 0
    features: Counter[int] = field(default_factory=Counter)
    regimes: Counter[str] = field(default_factory=Counter)
    early_regimes: Counter[str] = field(default_factory=Counter)
    late_regimes: Counter[str] = field(default_factory=Counter)
    calibration: list[int] = field(default_factory=lambda: [0] * 10)
    operational: OperationalMetrics | None = field(init=False)

    def __post_init__(self) -> None:
        self.operational = OperationalMetrics(self.cohort.operational) if self.cohort.operational is not None else None

    def includes(self, row: Forecast) -> bool:
        scope = self.cohort
        return (
            (scope.asset is None or scope.asset == row.asset)
            and (scope.region is None or scope.region == row.region)
            and (scope.regime is None or scope.regime == row.regime)
        )

    def add(
        self,
        row: Forecast,
        label: Outcome | None,
        *,
        eligible: bool,
        feature_stale: bool,
        label_stale: bool,
        classifier_cutoff: int,
        latter_half: bool,
        telemetry_stale: bool = False,
    ) -> None:
        enhanced = self.cohort.reliability is not None
        probability = row.probability_bps
        usable_label = eligible and label is not None and not label_stale
        usable_features = not feature_stale and (not enhanced or row.feature_bin is not None)
        self.forecasts += 1
        self.eligible += eligible
        self.missing += row.feature_bin is None or (not enhanced and probability is None)
        self.stale += feature_stale or label_stale
        if self.operational is not None and row.telemetry is not None and not telemetry_stale:
            self.operational.add(row.telemetry)
        if not enhanced or not feature_stale:
            self.regimes[row.regime] += 1
        if enhanced:
            self.labelled += usable_label
            self.abstained += probability is None and row.feature_bin is not None and not feature_stale
            if not feature_stale:
                (self.late_regimes if latter_half else self.early_regimes)[row.regime] += 1
        if row.feature_bin is not None and not feature_stale:
            self.features[row.feature_bin] += 1
        if row.cost_microusd is not None:
            self.costs += 1
            self.cost_sum += row.cost_microusd
        if usable_label and usable_features and label is not None and probability is not None:
            self.scored += 1
            predicted = probability >= classifier_cutoff
            self.errors += predicted != label.observed
            self.negatives += not label.observed
            self.false_positives += predicted and not label.observed
            residual = probability - 10_000 * label.observed
            self.calibration[min(probability // 1000, 9)] += residual
            if enhanced:
                self.brier_sum += residual**2

    def report(self) -> CohortReport:
        cohort = self.cohort
        bound = cohort.limits
        reference = dict(enumerate(cohort.feature_reference))
        n_features = sum(self.features.values())
        ood = sum(count for key, count in self.features.items() if not reference.get(key))
        feature_tv = _distance(self.features, reference, n_features)
        regime_ref = {entry.regime: entry.weight_bps for entry in cohort.regime_reference}
        n_regimes = sum(self.regimes.values())
        regime_tv = _distance(self.regimes, regime_ref, n_regimes)
        fm, lm = cohort.minimum_forecasts, cohort.minimum_labels
        findings: tuple[Finding, ...] = (
            _finding("missing", 10_000 * self.missing, self.forecasts, fm, bound.missing_bps),
            _finding("stale_evidence", 10_000 * self.stale, self.forecasts, fm, bound.stale_bps),
            _finding(
                "coverage_shortfall",
                10_000 * (self.eligible - self.scored),
                self.eligible,
                lm,
                bound.coverage_shortfall_bps,
            ),
            _finding("out_of_distribution", 10_000 * ood, n_features, fm, bound.out_of_distribution_bps),
            _finding("feature_shift", feature_tv, n_features, fm, bound.feature_shift_bps),
            _finding("regime_shift", regime_tv, n_regimes, fm, bound.regime_shift_bps),
            _finding("error", 10_000 * self.errors, self.scored, lm, bound.error_bps),
            _finding("calibration", sum(map(abs, self.calibration)), self.scored, lm, bound.calibration_bps),
            _finding(
                "false_positive",
                10_000 * self.false_positives,
                self.negatives,
                cohort.minimum_negatives,
                bound.false_positive_bps,
            ),
            _finding("cost_microusd", self.cost_sum, self.costs, fm, bound.cost_microusd),
        )
        reliability = None
        if cohort.reliability is not None:
            controls = self._reliability_findings(cohort.reliability)
            predictive = {
                row.status
                for row in (*findings, *controls)
                if row.name in ("error", "calibration", "false_positive", "brier")
            }
            incomplete = any(
                row.status != "within_limit"
                for row in (*findings, *controls)
                if row.name in ("arrival_shortfall", "label_shortfall", "coverage_shortfall")
            )
            reliability = ForecastReliability(
                labelled=self.labelled,
                abstained=self.abstained,
                status="unknown"
                if self.stale or incomplete or "unknown" in predictive
                else "degraded"
                if "breach" in predictive
                else "healthy",
            )
            findings += controls
        if self.operational is not None:
            findings += self.operational.findings(self.forecasts, fm)
        return CohortReport(
            name=cohort.name,
            forecasts=self.forecasts,
            pending=self.forecasts - self.eligible,
            eligible=self.eligible,
            scored=self.scored,
            findings=findings,
            reliability=reliability,
        )

    def _reliability_findings(self, limits: ReliabilityLimits) -> tuple[Finding, ...]:
        early, late = self.early_regimes.total(), self.late_regimes.total()
        samples = min(early, late)
        transition = None
        if samples >= limits.minimum_per_half:
            distance = sum(
                max(count * late - self.late_regimes[key] * early, 0) for key, count in self.early_regimes.items()
            )
            transition = _ceil(distance * 10_000, early * late)
        expected = limits.expected_forecasts
        return (
            _finding(
                "arrival_shortfall",
                10_000 * max(expected - self.forecasts, 0),
                expected,
                1,
                limits.arrival_shortfall_bps,
            ),
            _finding(
                "label_shortfall",
                10_000 * (self.eligible - self.labelled),
                self.eligible,
                self.cohort.minimum_labels,
                limits.label_shortfall_bps,
            ),
            _finding(
                "abstention",
                10_000 * self.abstained,
                self.forecasts,
                self.cohort.minimum_forecasts,
                limits.abstention_bps,
            ),
            _finding("brier", self.brier_sum, self.scored, self.cohort.minimum_labels, limits.brier_bps, scale=10_000),
            Finding(
                name="regime_transition",
                value=transition,
                limit=limits.regime_transition_bps,
                samples=samples,
                status="unknown"
                if transition is None
                else "breach"
                if transition > limits.regime_transition_bps
                else "within_limit",
            ),
        )


def _distance[K](actual: Counter[K], reference: dict[K, int], size: int) -> int:
    # Each vector has the same total mass, so the positive differences are half the L1 distance.
    return sum(max(count * 10_000 - reference.get(key, 0) * size, 0) for key, count in actual.items())
