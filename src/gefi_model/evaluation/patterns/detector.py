"""One causal state machine for streaming and batch recognition."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from itertools import pairwise
from typing import Literal

from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.patterns.records import Bar, Direction, Event, FieldName, Kind, Market, Rules, SourceCells

Invalidation = Literal[
    "trend_loses_momentum",
    "range_breaks",
    "close_back_inside",
    "close_reclaims_level",
    "later_higher_peak",
    "new_drawdown",
    "gap_fills",
    "volume_source_corrected",
    "volume_returns_to_reference",
    "volatility_subsides",
    "pivot_extreme_breached",
    "previous_trend_resumes",
]


def check_bar(market: Market, row: Bar) -> None:
    if (row.market, row.unit) != (market.id, market.unit):
        raise EvalError("pattern_market_unit_mismatch")
    if row.observed_at < market.close_time(row.slot):
        raise EvalError("pattern_observation_before_close")


def unavailable(market: Market, row: Bar) -> str | None:
    if row.state != "priced":
        return row.state
    if row.observed_at >= market.close_time(row.slot + 1):
        return "late"
    return "zero_volume" if row.volume == 0 else None


@dataclass(frozen=True)
class Candle:
    bar: Bar
    open: int
    high: int
    low: int
    close: int

    @cached_property
    def identity(self) -> str:
        return self.bar.identity()

    @property
    def slot(self) -> int:
        return self.bar.slot


def candle(row: Bar) -> Candle:
    if row.open is None or row.high is None or row.low is None or row.close is None:
        raise EvalError("pattern_ohlc_missing")
    return Candle(row, row.open, row.high, row.low, row.close)


def _signed(delta: int, base: int, threshold: int) -> Direction:
    if abs(delta) * 10_000 < base * threshold:
        return "neutral"
    return "up" if delta > 0 else "down"


@dataclass(frozen=True)
class Pivot:
    center: Candle
    window: tuple[Candle, ...]


@dataclass(frozen=True)
class Break:
    trigger: Candle
    level: int
    prior: tuple[Candle, ...]


@dataclass(frozen=True)
class Detection:
    events: tuple[Event, ...]
    rows: int
    eligible: int
    abstained: dict[str, int]
    volume_eligible: int | None = None
    volume_abstained: dict[str, int] | None = None


class Detector:
    def __init__(self, market: Market, rules: Rules) -> None:
        if market.price_basis != "price":
            raise EvalError("pattern_price_basis_unsupported")
        self.market, self.rules = market, rules
        volume_width = (
            rules.volume_shift.reference_bars + rules.volume_shift.confirmation_bars if rules.volume_shift else 0
        )
        self._width = max(rules.lookback + 1, 2 * rules.pivot_delay + 1, rules.confirmation + 1, 4, volume_width)
        self.rows = self.eligible = 0
        self.abstained: Counter[str] = Counter()
        self.volume_eligible = 0
        self.volume_abstained: Counter[str] = Counter()
        self._last: Bar | None = None
        self._reset()

    def _reset(self) -> None:
        self._window: deque[Candle] = deque(maxlen=self._width)
        self._pivots: dict[str, Pivot] = {}
        self._breaks: dict[Direction, Break] = {}
        self._peak: Candle | None = None
        self._drawn: Candle | None = None
        self._trend_rows: tuple[Candle, ...] = ()
        self._trend: Direction = "neutral"
        self._volume_direction: Direction = "neutral"
        self._range = self._volatile = False

    def _event(
        self,
        kind: Kind,
        direction: Direction,
        anchor: Candle,
        now: Candle,
        rows: Iterable[Candle],
        invalidation: Invalidation,
        fields: tuple[FieldName, ...],
        *,
        level: int | None = None,
    ) -> Event:
        cells = tuple(
            SourceCells(
                slot=row.slot,
                observed_at=row.bar.observed_at,
                revision=row.bar.revision,
                row_sha256=row.identity,
                fields=fields,
            )
            for _, row in sorted({item.slot: item for item in rows}.items())
        )
        delay = now.slot - anchor.slot
        return Event(
            detector="market-patterns.v2" if kind == "volume_regime_shift" else "market-patterns.v1",
            market=self.market,
            rules=self.rules,
            kind=kind,
            direction=direction,
            anchor_slot=anchor.slot,
            published_slot=now.slot,
            first_observable_at=now.bar.observed_at,
            confirmation_delay_bars=delay,
            evidence=cells,
            level=level,
            confidence_basis="delayed_confirmation" if delay else "deterministic_threshold",
            invalidation=invalidation,
        )

    def push(self, row: Bar) -> tuple[Event, ...]:
        """Accept one finalized vintage. Discontinuities reset the episode before the next usable bar."""
        check_bar(self.market, row)
        last = self._last
        if last is not None and (row.slot <= last.slot or row.observed_at < last.observed_at):
            raise EvalError("pattern_bars_out_of_order")
        self.rows += 1
        self._last = row
        if last is not None and row.slot != last.slot + 1:
            self.abstained["unsupplied_slots"] += row.slot - last.slot - 1
            self._reset()
        if problem := unavailable(self.market, row):
            self.abstained[problem] += 1
            if self.rules.volume_shift is not None:
                self.volume_abstained[problem] += 1
            self._reset()
            return ()
        now = candle(row)
        prior = tuple(self._window)
        self._window.append(now)
        if len(prior) < self.rules.lookback:
            self.abstained["warmup"] += 1
            if self.rules.volume_shift is not None:
                self.volume_abstained["warmup"] += 1
            if self._peak is None or now.close > self._peak.close:
                self._peak = now
            return ()
        self.eligible += 1
        history = prior[-self.rules.lookback :]
        return (
            *self._direction(history, now),
            *self._breakouts(history, now),
            *self._drawdown(now),
            *self._pivots_at(now),
            *self._volume_shift(now),
        )

    def _volume_shift(self, now: Candle) -> tuple[Event, ...]:
        rule = self.rules.volume_shift
        if rule is None:
            return ()
        need = rule.reference_bars + rule.confirmation_bars
        rows = tuple(self._window)[-need:]
        observed = [row.bar.volume for row in rows if row.bar.volume is not None]
        if len(observed) != need:
            self.volume_abstained["warmup" if len(rows) < need else "volume_unknown"] += 1
            self._volume_direction = "neutral"
            return ()
        self.volume_eligible += 1
        reference = sorted(observed[: rule.reference_bars])
        current = observed[rule.reference_bars :]
        twice_median = reference[(len(reference) - 1) // 2] + reference[len(reference) // 2]
        side: Direction = "neutral"
        if min(current) * 200 >= twice_median * rule.change_percent:
            side = "up"
        elif max(current) * 2 * rule.change_percent <= twice_median * 100:
            side = "down"
        previous, self._volume_direction = self._volume_direction, side
        if side == "neutral" or side == previous:
            return ()
        return (self._event("volume_regime_shift", side, rows[rule.reference_bars], now, rows,
                            "volume_returns_to_reference", ("volume",)),)  # fmt: skip

    def _direction(self, history: tuple[Candle, ...], now: Candle) -> list[Event]:
        events = []
        last = history[-1]
        trend = _signed(now.close - history[0].close, history[0].close, self.rules.trend_bps)
        changes = tuple(b.close - a.close for a, b in zip(history, (*history[1:], now), strict=True))
        support = sum(change > 0 if trend == "up" else change < 0 for change in changes)
        if support * 2 <= len(changes):
            trend = "neutral"
        if trend != "neutral" and trend != self._trend:
            events.append(self._event("trend", trend, now, now, (*history, now), "trend_loses_momentum", ("close",)))
        counter = _signed(now.close - last.close, last.close, self.rules.reversal_bps)
        if self._trend != "neutral" and counter not in ("neutral", self._trend):
            events.append(
                self._event(
                    "reversal_candidate",
                    counter,
                    now,
                    now,
                    (*self._trend_rows, *history, now),
                    "previous_trend_resumes",
                    ("close",),
                )
            )
        self._trend = trend
        self._trend_rows = (*history, now)
        top = max(now.high, *(b.high for b in history))
        bottom = min(now.low, *(b.low for b in history))
        ranged = (top - bottom) * 10_000 <= bottom * self.rules.range_bps
        if ranged and not self._range:
            events.append(self._event("range", "neutral", now, now, (*history, now), "range_breaks", ("high", "low")))
        self._range = ranged
        gap = _signed(now.open - last.close, last.close, self.rules.gap_bps)
        if gap != "neutral":
            events.append(
                self._event("price_gap", gap, now, now, (last, now), "gap_fills", ("open", "close"), level=last.close)
            )
        previous = (*history[-3:], now)
        volatile = all(
            _signed(b.close - a.close, a.close, self.rules.volatility_bps) != "neutral" for a, b in pairwise(previous)
        )
        if volatile and not self._volatile:
            events.append(
                self._event("volatility_cluster", "neutral", now, now, previous, "volatility_subsides", ("close",))
            )
        self._volatile = volatile
        return events

    def _breakouts(self, prior: tuple[Candle, ...], now: Candle) -> list[Event]:
        found = []
        levels: tuple[tuple[Direction, int], ...] = (
            ("up", max(b.high for b in prior)),
            ("down", min(b.low for b in prior)),
        )
        for side, level in levels:
            sign = 1 if side == "up" else -1
            if waiting := self._breaks.get(side):
                back_inside = sign * (now.close - waiting.level) <= 0
                ready = now.slot - waiting.trigger.slot >= self.rules.confirmation
                if back_inside or ready:
                    del self._breaks[side]
                    kind: Kind = "false_breakout" if back_inside else "confirmed_breakout"
                    invalidation: Invalidation = "close_reclaims_level" if back_inside else "close_back_inside"
                    life = tuple(b for b in self._window if b.slot >= waiting.trigger.slot)
                    found.append(
                        self._event(
                            kind,
                            side,
                            waiting.trigger,
                            now,
                            (*waiting.prior, *life),
                            invalidation,
                            ("high", "low", "close"),
                            level=waiting.level,
                        )
                    )
                continue
            if sign * (now.close - level) * 10_000 < level * self.rules.breakout_bps:
                continue
            self._breaks[side] = Break(now, level, prior)
            found.append(
                self._event(
                    "breakout",
                    side,
                    now,
                    now,
                    (*prior, now),
                    "close_back_inside",
                    ("high", "low", "close"),
                    level=level,
                )
            )
            volume = now.bar.volume
            past = tuple(b.bar.volume for b in prior)
            if volume is not None and all(v is not None and v > 0 for v in past):
                total = sum(v for v in past if v is not None)
                if volume * len(prior) * 100 >= total * self.rules.volume_percent:
                    found.append(
                        self._event(
                            "volume_confirmation",
                            side,
                            now,
                            now,
                            (*prior, now),
                            "volume_source_corrected",
                            ("high", "low", "close", "volume"),
                            level=level,
                        )
                    )
        return found

    def _drawdown(self, now: Candle) -> tuple[Event, ...]:
        peak = self._peak
        if peak is None:
            self._peak = now
            return ()
        if now.close >= peak.close:
            lived = self._drawn
            self._drawn = None
            self._peak = now
            if lived is not None:
                return (
                    self._event(
                        "recovery", "up", peak, now, (peak, lived, now), "new_drawdown", ("close",), level=peak.close
                    ),
                )
        elif not self._drawn and _signed(now.close - peak.close, peak.close, self.rules.drawdown_bps) == "down":
            self._drawn = now
            return (
                self._event(
                    "drawdown", "down", peak, now, (peak, now), "later_higher_peak", ("close",), level=peak.close
                ),
            )
        return ()

    def _pivots_at(self, now: Candle) -> tuple[Event, ...]:
        span = self.rules.pivot_delay
        window = tuple(self._window)[-(2 * span + 1) :]
        if len(window) < 2 * span + 1:
            return ()
        center = window[span]
        others = (*window[:span], *window[span + 1 :])
        high = all(center.high > b.high for b in others)
        low = all(center.low < b.low for b in others)
        if high and low:
            # OHLC does not reveal the ordering of both extremes inside this bar.
            self._pivots.clear()
            return ()
        if not (high or low):
            return ()
        name, opposite = ("high", "low") if high else ("low", "high")
        older, middle = self._pivots.get(name), self._pivots.get(opposite)
        self._pivots[name] = Pivot(center, window)
        if older is None or middle is None or not older.center.slot < middle.center.slot < center.slot:
            return ()
        if center.slot - older.center.slot > self.rules.pivot_separation:
            return ()
        a, b, valley = (
            (older.center.high, center.high, middle.center.low)
            if high
            else (older.center.low, center.low, middle.center.high)
        )
        retrace = min(a, b) - valley if high else valley - max(a, b)
        if (
            abs(a - b) * 10_000 > min(a, b) * self.rules.pivot_similarity_bps
            or retrace * 10_000 < min(a, b) * self.rules.reversal_bps
        ):
            return ()
        return (
            self._event(
                "double_top" if high else "double_bottom",
                "down" if high else "up",
                center,
                now,
                (*older.window, *middle.window, *window),
                "pivot_extreme_breached",
                ("high", "low"),
                level=b,
            ),
        )


def detect(market: Market, rules: Rules, rows: Iterable[Bar]) -> Detection:
    stream = Detector(market, rules)
    events = tuple(event for row in rows for event in stream.push(row))
    return Detection(
        events, stream.rows, stream.eligible, dict(stream.abstained),
        stream.volume_eligible if rules.volume_shift else None,
        dict(stream.volume_abstained) if rules.volume_shift else None,
    )  # fmt: skip
