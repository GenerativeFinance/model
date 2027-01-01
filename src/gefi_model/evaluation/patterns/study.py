"""Registered walk-forward directional forecasts and separate executable outcomes."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from gefi_model.evaluation.canonical import EvalError, digest, frac
from gefi_model.evaluation.patterns.detector import Detector, unavailable
from gefi_model.evaluation.patterns.paired import interval
from gefi_model.evaluation.patterns.records import Bar, Market
from gefi_model.evaluation.patterns.study_spec import (
    BASELINES,
    PPM,
    YEAR,
    Costs,
    Member,
    Plan,
    Tape,
    keyed_hash,
    tape_identity,
)

Json = dict[str, Any]


def _sign(x: int | Fraction) -> int:
    return (x > 0) - (x < 0)


def _ratio(numerator: int, denominator: int) -> int:
    return round(Fraction(numerator * PPM, denominator))


@dataclass(frozen=True)
class Feature:
    slot: int
    observed: int
    momentum: int
    band: int
    signals: tuple[int, ...]


@dataclass(frozen=True)
class Outcome:
    exit_slot: int
    observed: int
    direction: int
    gross: int


@dataclass(frozen=True)
class Case:
    slot: int
    feature: Feature | None
    outcome: Outcome | None
    reason: str | None


def _sealed_tapes(plan: Plan, tapes: Sequence[Tape]) -> dict[str, Tape]:
    indexed = {t.market.id: t for t in tapes}
    if len(indexed) != len(tapes) or set(indexed) != {row.market.id for row in plan.universe}:
        raise EvalError("study_universe_mismatch")
    for member in plan.universe:
        t = indexed[member.market.id]
        if (
            t.market != member.market
            or not t.bars
            or (t.bars[0].slot, t.bars[-1].slot) != (member.first_slot, member.last_slot)
            or tape_identity(t) != member.tape_sha256
        ):
            raise EvalError("study_tape_mismatch")
    return indexed


def _features(plan: Plan, tape: Tape, bars: dict[int, Bar]) -> dict[int, Feature]:
    detectors = tuple(Detector(tape.market, variant.rules) for variant in plan.variants)
    fitted: dict[int, Feature] = {}
    lag = plan.first_feature_lookback
    for bar in tape.bars:
        votes = []
        for detector in detectors:
            directions = tuple(event.direction for event in detector.push(bar) if event.kind == plan.family)
            vote = _sign(directions.count("up") - directions.count("down"))
            # A neutral event (for example volatility clustering) carries information distinct from absence.
            votes.append(vote or (2 if directions else 0))
        if bar.slot % plan.stride or bar.slot >= plan.stop_test:
            continue
        past = [bars.get(index) for index in range(bar.slot - lag, bar.slot)]
        clean = [b for b in past if b is not None and unavailable(tape.market, b) is None]
        if len(clean) != lag or unavailable(tape.market, bar) is not None:
            continue
        start, close = clean[0].close, bar.close
        if start is None or close is None:
            raise EvalError("study_missing_price")
        high = max(b.high for b in clean if b.high is not None)
        low = min(b.low for b in clean if b.low is not None)
        band = 1 if close > high else -1 if close < low else 0
        fitted[bar.slot] = Feature(bar.slot, bar.observed_at, _ratio(close - start, start), band, tuple(votes))
    return fitted


def _outcome(
    market: Market, bars: dict[int, Bar], origin: Feature, horizon: int, entry_lag: int, cutoff: int
) -> tuple[Outcome | None, str | None]:
    first = origin.slot + entry_lag
    last = first + horizon
    if origin.observed >= market.close_time(first - 1):
        return None, "entry_before_observation"
    path = [bars.get(slot) for slot in range(origin.slot + 1, last + 1)]
    for row in path:
        if row is None:
            return None, "missing_calendar_path"
        if problem := unavailable(market, row):
            return None, problem
    start, end = bars[first], bars[last]
    if end.observed_at > cutoff:
        return None, "label_after_cutoff"
    if start.open is None or end.open is None:
        return None, "missing_fill"
    difference = end.open - start.open
    return Outcome(last, end.observed_at, _sign(difference), _ratio(difference, start.open)), None


def _cases(plan: Plan, tape: Tape) -> dict[int, tuple[Case, ...]]:
    bars = {row.slot: row for row in tape.bars}
    features = _features(plan, tape, bars)
    result: dict[int, tuple[Case, ...]] = {}
    for horizon in plan.horizons:
        rows = []
        for slot in range(0, plan.stop_test, plan.stride):
            feature = features.get(slot)
            outcome, reason = (
                _outcome(tape.market, bars, feature, horizon, plan.entry_lag, plan.outcome_cutoff)
                if feature is not None
                else (None, "no_visible_feature")
            )
            rows.append(Case(slot, feature, outcome, reason))
        result[horizon] = tuple(rows)
    return result


@dataclass(frozen=True)
class Fitted:
    center: Fraction
    spread: Fraction
    frequency: int
    rates: tuple[dict[tuple[int, int], int], ...]
    sources: str


def _band(momentum: int, center: Fraction, spread: Fraction) -> int:
    return _sign(momentum - center) if abs(momentum - center) > spread else 0


def _fit(plan: Plan, rows: list[tuple[str, Feature, Outcome]]) -> Fitted:
    count = len(rows)
    center = Fraction(sum(row.momentum for _, row, _ in rows), count)
    spread = sum((abs(row.momentum - center) for _, row, _ in rows), Fraction()) / count
    frequency = _ratio(sum(result.direction > 0 for _, _, result in rows), count)
    total: list[Counter[tuple[int, int]]] = [Counter() for _ in plan.variants]
    positive: list[Counter[tuple[int, int]]] = [Counter() for _ in plan.variants]
    for _, row, label in rows:
        mood = _band(row.momentum, center, spread)
        for i, side in enumerate(row.signals):
            total[i][side, mood] += 1
            positive[i][side, mood] += label.direction > 0
    return Fitted(
        center,
        spread,
        frequency,
        tuple(
            {key: _ratio(positive[i][key], samples) for key, samples in counts.items() if samples >= plan.minimum_train}
            for i, counts in enumerate(total)
        ),
        keyed_hash(
            [market, f.slot, f.observed, f.momentum, list(f.signals), o.exit_slot, o.observed, o.direction]
            for market, f, o in rows
        ),
    )


@dataclass(frozen=True)
class Call:
    stance: int
    up: int


def _rate_call(up: int) -> Call:
    return Call(_sign(up - PPM // 2), up)


def _calls(row: Feature, trained: Fitted) -> tuple[Call, ...]:
    trend = _sign(row.momentum)
    mood = _band(row.momentum, trained.center, trained.spread)
    return (
        Call(0, 0),
        _rate_call(trained.frequency),
        Call(trend, 500_000 + 100_000 * trend),
        Call(-trend, 500_000 - 100_000 * trend),
        Call(row.band, 500_000 + 100_000 * row.band),
        *(
            _rate_call(rates.get((side, mood), trained.frequency))
            for side, rates in zip(row.signals, trained.rates, strict=True)
        ),
    )


def _net(gross: int, side: int, costs: Costs, elapsed: int) -> int:
    if not side:
        return 0
    commission = 200 * (costs.fee_bps_per_side + costs.slippage_bps_per_side)
    carry = costs.financing_bps_yearly + (costs.borrow_bps_yearly if side < 0 else 0)
    return gross - commission - round(Fraction(carry * 100 * elapsed, YEAR))


@dataclass
class Arm:
    samples: int = 0
    correct: int = 0
    squared_error: int = 0
    calibration: list[int] = field(default_factory=lambda: [0] * 10)
    gross: int = 0
    costed: int = 0
    executed_gross: int = 0
    borrow_refusals: int = 0
    net: int = 0
    turnover: int = 0
    equity: int = PPM
    peak: int = PPM
    drawdown: int = 0
    exhausted: bool = False
    paired_net: list[tuple[int, int]] = field(default_factory=list)
    paired_brier: list[tuple[int, int]] = field(default_factory=list)

    def add(
        self,
        call: Call,
        outcome: Outcome,
        *,
        pnl: int | None,
        executed: int,
        brier: int,
        baseline: tuple[int | None, int],
        slot: int,
        stride: int,
    ) -> None:
        self.samples += 1
        self.correct += call.stance == outcome.direction
        self.squared_error += brier
        self.calibration[min(call.up // 100_000, 9)] += call.up - (PPM if outcome.direction > 0 else 0)
        self.gross += call.stance * outcome.gross
        self.paired_brier.append((slot // stride, baseline[1] - brier))
        if pnl is None:
            return
        self.costed += 1
        self.executed_gross += executed * outcome.gross
        self.borrow_refusals += call.stance < 0 and not executed
        self.net += pnl
        if baseline[0] is not None:
            self.paired_net.append((slot // stride, pnl - baseline[0]))
        if not self.exhausted:
            self.turnover += 2 * abs(executed)
            self.equity = max(0, round(Fraction(self.equity * (PPM + pnl), PPM)))
            self.exhausted = not self.equity
            self.peak = max(self.peak, self.equity)
            self.drawdown = max(self.drawdown, _ratio(self.peak - self.equity, self.peak))

    def report(self, plan: Plan, *, market: Member, candidate: bool, complete: bool, looks: int | None) -> Json:
        n = self.samples
        priced = market.costs is not None
        net_interval = interval(self.paired_net, plan, looks=looks) if priced and candidate else None
        brier_interval = interval(self.paired_brier, plan, looks=looks) if candidate else None
        band = net_interval["interval_ppm"] if net_interval is not None else None
        if not priced:
            economics = "costs_unavailable"
        elif not complete:
            economics = "incomplete_folds"
        elif not n:
            economics = "insufficient_evidence"
        elif not self.costed:
            economics = "insufficient_executable_fills"
        elif self.net <= 0:
            economics = "no_positive_net_observed"
        elif band is None:
            economics = "insufficient_paired_evidence" if candidate else "unassessed_baseline"
        else:
            economics = "positive_fixture_interval" if Fraction(band[0]) > 0 else "no_demonstrated_edge"
        result = {
            "scored": n,
            "accuracy": frac(Fraction(self.correct, n)) if n else None,
            "brier_ppm": frac(Fraction(self.squared_error, n)) if n else None,
            "calibration_ppm": frac(Fraction(sum(map(abs, self.calibration)), n)) if n else None,
            "gross_ppm": frac(Fraction(self.gross, n)) if n else None,
            "net_ppm": frac(Fraction(self.net, self.costed)) if self.costed else None,
            "turnover_sides": self.turnover if self.costed else None,
            "capital_index_ppm": self.equity if self.costed else None,
            "drawdown_ppm": self.drawdown if self.costed else None,
            "capital_exhausted": self.exhausted if self.costed else None,
            "economic_status": economics,
            "paired_net": net_interval,
            "paired_brier_gain": brier_interval,
        }
        if market.execution is not None:
            result.update(
                costed=self.costed,
                executable_gross_ppm=frac(Fraction(self.executed_gross, self.costed)) if self.costed else None,
                borrow_refusals=self.borrow_refusals if priced else None,
            )
        return result


@dataclass(frozen=True)
class Fold:
    start: int
    end: int
    train_from: int
    train_before: int
    sealed: bool


def _folds(plan: Plan) -> Iterator[Fold]:
    for start in range(plan.first_test, plan.stop_test, plan.fold_bars):
        end = start + plan.fold_bars
        cut = start - plan.embargo_bars
        yield Fold(start, end, cut - plan.train_bars, cut, end == plan.stop_test)


class Evaluator:
    def __init__(
        self,
        plan: Plan,
        tapes: Sequence[Tape],
        *,
        confirmatory_looks: int | None = None,
        sealed_markets: frozenset[str] | None = None,
    ) -> None:
        self.plan = plan
        self.series = {name: _cases(plan, tape) for name, tape in _sealed_tapes(plan, tapes).items()}
        self.confirmatory_looks = confirmatory_looks
        self.sealed_markets = sealed_markets if sealed_markets is not None else frozenset((plan.sealed_market,))
        self.unfillable = {
            member.market.id: frozenset(member.execution.unfillable_slots)
            for member in plan.universe
            if member.execution is not None
        }
        self.names = (*BASELINES, *(v.id for v in plan.variants))
        self.primary = self.names.index(plan.primary_baseline)
        self.arms: dict[tuple[str, str, int, str], Arm] = defaultdict(Arm)
        self.failures: Counter[str] = Counter()

    def _trained(self, fold: Fold, horizon: int) -> tuple[Fitted | None, int, int]:
        plan = self.plan
        first = (fold.train_from + plan.stride - 1) // plan.stride
        end = (fold.train_before + plan.stride - 1) // plan.stride
        picked = []
        purged = 0
        for member in plan.universe:
            if member.market.id in self.sealed_markets:
                continue
            cut = member.market.close_time(fold.train_before - 1)
            for cell in self.series[member.market.id][horizon][first:end]:
                f, o = cell.feature, cell.outcome
                if f is None or o is None:
                    continue
                if o.exit_slot >= fold.train_before or o.observed > cut:
                    purged += 1
                else:
                    picked.append((member.market.id, f, o))
        return (_fit(plan, picked) if len(picked) >= plan.minimum_train else None), len(picked), purged

    def _score(
        self, market: Member, cells: Sequence[Case], horizon: int, trained: Fitted | None, partition: str
    ) -> Json:
        name = market.market.id
        excluded: Counter[str] = Counter()
        unfillable = self.unfillable.get(name, frozenset())
        shortable = market.execution is None or market.execution.shortable
        missing_fills = 0
        calls_log = []
        scored = 0
        for cell in cells:
            f, o = cell.feature, cell.outcome
            if f is not None and trained is not None:
                calls = _calls(f, trained)
                calls_log.append([cell.slot, [[call.stance, call.up] for call in calls]])
            else:
                excluded[cell.reason or "insufficient_training"] += 1
                continue
            if o is None:
                excluded[cell.reason or "missing_outcome"] += 1
                continue
            scored += 1
            fill_missing = f.slot + self.plan.entry_lag in unfillable or o.exit_slot in unfillable
            missing_fills += fill_missing
            executed = tuple(p.stance if shortable else max(0, p.stance) for p in calls)
            costs = market.costs
            pnl = tuple(
                _net(side * o.gross, side, costs, horizon * market.market.step_seconds)
                if costs is not None and not fill_missing
                else None
                for side in executed
            )
            losses = tuple(round(Fraction((p.up - (PPM if o.direction > 0 else 0)) ** 2, PPM)) for p in calls)
            base = pnl[self.primary], losses[self.primary]
            for i, method in enumerate(self.names):
                self.arms[partition, name, horizon, method].add(
                    calls[i],
                    o,
                    pnl=pnl[i],
                    executed=executed[i],
                    brier=losses[i],
                    baseline=base,
                    slot=cell.slot,
                    stride=self.plan.stride,
                )
        if not scored:
            self.failures["empty_market_fold"] += 1
        report = {
            "market": name,
            "scheduled": len(cells),
            "scored": scored,
            "exclusions": dict(sorted(excluded.items())),
            "predictions_sha256": keyed_hash(calls_log),
        }
        if market.execution is not None:
            report["unavailable_execution_fills"] = missing_fills
        return report

    def run(self) -> Json:
        plan = self.plan
        reports = []
        for fold in _folds(plan):
            start = (fold.start + plan.stride - 1) // plan.stride
            end = (fold.end + plan.stride - 1) // plan.stride
            for horizon in plan.horizons:
                trained, length, purged = self._trained(fold, horizon)
                if trained is None:
                    self.failures["insufficient_training_fold"] += 1
                partition = "holdout" if fold.sealed else "development"
                cohort = [
                    self._score(member, self.series[member.market.id][horizon][start:end], horizon, trained, partition)
                    for member in plan.universe
                    if fold.sealed or member.market.id not in self.sealed_markets
                ]
                reports.append(
                    {
                        "start": fold.start,
                        "end": fold.end,
                        "sealed_time": fold.sealed,
                        "horizon": horizon,
                        "train_from": fold.train_from,
                        "train_before": fold.train_before,
                        "trained": length,
                        "purged": purged,
                        "training_sha256": trained.sources if trained is not None else None,
                        "transform": [frac(trained.center), frac(trained.spread)] if trained is not None else None,
                        "markets": cohort,
                    }
                )
        by_market = [
            {
                "market": member.market.id,
                "partition": partition,
                "horizon": horizon,
                "method": method,
                **self.arms[partition, member.market.id, horizon, method].report(
                    plan,
                    market=member,
                    candidate=method not in BASELINES,
                    complete=not self.failures,
                    looks=self.confirmatory_looks
                    if partition == "holdout" and member.market.id in self.sealed_markets
                    else None,
                ),
            }
            for member in plan.universe
            for partition in (("holdout",) if member.market.id in self.sealed_markets else ("development", "holdout"))
            for horizon in plan.horizons
            for method in self.names
        ]
        result = {
            "format": "gefi.model.market-pattern-study-result.v1",
            "integration": "mock",
            "qualifies": "nothing",
            "plan_sha256": digest(plan.to_wire()),
            "sealed_market": plan.sealed_market,
            "variants": [v.id for v in plan.variants],
            "tuning_budget": plan.tuning_budget,
            "multiplicity_looks": plan.looks,
            "status": "incomplete_folds" if self.failures else "synthetic_scored",
            "failures": dict(sorted(self.failures.items())),
            "folds": reports,
            "results": by_market,
        }
        if len(self.sealed_markets) > 1:
            result["sealed_markets"] = sorted(self.sealed_markets)
        return result


def evaluate(plan: Plan, tapes: Sequence[Tape]) -> Json:
    return Evaluator(plan, tapes).run()
