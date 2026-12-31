"""One-pass statistics over a bounded financial shadow window."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from gefi_model.ops.monitoring_records import Cohort, CohortReport, Finding, Forecast, Outcome


def _ceil(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def _finding(name: str, numerator: int, samples: int, minimum: int, limit: int) -> Finding:
    if samples < minimum:
        return Finding(name=name, value=None, limit=limit, samples=samples, status="unknown")
    value = _ceil(numerator, samples)
    return Finding(
        name=name, value=value, limit=limit, samples=samples, status="breach" if value > limit else "within_limit"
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
    features: Counter[int] = field(default_factory=Counter)
    regimes: Counter[str] = field(default_factory=Counter)
    calibration: list[int] = field(default_factory=lambda: [0] * 10)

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
    ) -> None:
        self.forecasts += 1
        self.eligible += eligible
        self.missing += row.probability_bps is None or row.feature_bin is None
        self.stale += feature_stale or label_stale
        self.regimes[row.regime] += 1
        if row.feature_bin is not None and not feature_stale:
            self.features[row.feature_bin] += 1
        if row.cost_microusd is not None:
            self.costs += 1
            self.cost_sum += row.cost_microusd
        probability = row.probability_bps
        if eligible and not feature_stale and not label_stale and label is not None and probability is not None:
            self.scored += 1
            predicted = probability >= classifier_cutoff
            self.errors += predicted != label.observed
            self.negatives += not label.observed
            self.false_positives += predicted and not label.observed
            self.calibration[min(probability // 1000, 9)] += probability - 10_000 * label.observed

    def report(self) -> CohortReport:
        cohort = self.cohort
        bound = cohort.limits
        reference = dict(enumerate(cohort.feature_reference))
        n_features = sum(self.features.values())
        ood = sum(count for key, count in self.features.items() if not reference.get(key))
        feature_tv = _distance(self.features, reference, n_features)
        regime_ref = {entry.regime: entry.weight_bps for entry in cohort.regime_reference}
        regime_tv = _distance(self.regimes, regime_ref, self.forecasts)
        fm, lm = cohort.minimum_forecasts, cohort.minimum_labels
        findings = (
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
            _finding("regime_shift", regime_tv, self.forecasts, fm, bound.regime_shift_bps),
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
        return CohortReport(
            name=cohort.name,
            forecasts=self.forecasts,
            pending=self.forecasts - self.eligible,
            eligible=self.eligible,
            scored=self.scored,
            findings=findings,
        )


def _distance[K](actual: Counter[K], reference: dict[K, int], size: int) -> int:
    # Each vector has the same total mass, so the positive differences are half the L1 distance.
    return sum(max(count * 10_000 - reference.get(key, 0) * size, 0) for key, count in actual.items())
