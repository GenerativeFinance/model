"""Trailing market descriptors computed only from rows known at the decision clock."""

from __future__ import annotations

from collections import deque
from itertools import pairwise
from math import isqrt
from typing import Annotated, Literal

from pydantic import Field

from gefi_model.canonical import digest
from gefi_model.contracts.common import Digest, Identifier, Model
from gefi_model.errors import GefiModelError

PPM = 1_000_000
FEATURES = (
    "return_ppm",
    "absolute_drift_ppm",
    "volatility_ppm",
    "drawdown_ppm",
    "peer_dispersion_ppm",
    "volume_multiple_ppm",
    "quoted_spread_ppm",
    "term_spread_ppm",
)
LINEAGE: Literal["gefi.model.trailing-regime-features.v1"] = "gefi.model.trailing-regime-features.v1"
Time = Annotated[int, Field(ge=0, le=10**11)]
ObservationValue = Annotated[int, Field(ge=-(10**9), le=10**9)]
Regime = Literal["trend", "range", "volatile"]
CLASSES: tuple[Regime, ...] = ("trend", "range", "volatile")


class RegimeError(GefiModelError):
    def __init__(self, code: str) -> None:
        super().__init__(code, code.replace("_", " "))


class Market(Model):
    id: Identifier
    venue: Identifier
    asset: Literal["equity", "fx", "commodity", "rate"]
    source_sha256: Digest
    epoch: Time
    cadence_seconds: Annotated[int, Field(ge=1, le=86400)]

    def close_at(self, slot: int) -> int:
        return self.epoch + (slot + 1) * self.cadence_seconds


class Aux(Model):
    available_at: Time
    peer_returns_ppm: Annotated[tuple[ObservationValue, ...], Field(max_length=8)] = ()
    spread_bps: Annotated[int, Field(ge=0, le=10**5)] | None = None
    short_bps: ObservationValue | None = None
    long_bps: ObservationValue | None = None


class Point(Model):
    slot: Annotated[int, Field(ge=0, le=10**8)]
    available_at: Time
    close: Annotated[int, Field(gt=0, le=10**12)] | None
    volume: Annotated[int, Field(ge=0, le=10**12)] | None = None
    tradable: bool = True
    aux: Aux | None = None


class FeaturePlan(Model):
    window: Annotated[int, Field(ge=4, le=64)] = 8
    decision_delay_seconds: Annotated[int, Field(ge=0, le=3600)] = 0


class FeatureRow(Model):
    format: Literal["gefi.model.trailing-regime-features.v1"] = LINEAGE
    market: Identifier
    slot: int
    decision_at: Time
    input_sha256: Digest
    core_status: Literal["ready", "warmup", "missing", "untradable"]
    values: Annotated[tuple[int | None, ...], Field(min_length=8, max_length=8)]


def _ratio(num: int, den: int) -> int:
    magnitude = (abs(num) * PPM + den // 2) // den
    return -magnitude if num < 0 else magnitude


def _aux(point: Point, cutoff: int, close_at: int) -> tuple[int | None, int | None, int | None, Aux | None]:
    raw = point.aux
    if raw is None or not close_at <= raw.available_at <= cutoff:
        return None, None, None, None
    peers = raw.peer_returns_ppm
    dispersion = max(peers) - min(peers) if len(peers) >= 2 else None
    spread = 100 * raw.spread_bps if raw.spread_bps is not None else None
    term = 100 * (raw.long_bps - raw.short_bps) if raw.long_bps is not None and raw.short_bps is not None else None
    return dispersion, spread, term, raw


class Trailing:
    """The stream never looks ahead to repair a late or missing slot."""

    def __init__(self, market: Market, plan: FeaturePlan) -> None:
        if plan.decision_delay_seconds >= market.cadence_seconds:
            raise RegimeError("regime_clock_ambiguous")
        self.market, self.plan = market, plan
        self._last = -1
        self._history: deque[tuple[int, int, int | None, str]] = deque(maxlen=plan.window + 1)

    def push(self, point: Point) -> FeatureRow:
        closed = self.market.close_at(point.slot)
        cutoff = closed + self.plan.decision_delay_seconds
        if point.slot <= self._last or point.available_at < closed:
            raise RegimeError("regime_observation_order")
        if point.slot != self._last + 1:
            self._history.clear()
        self._last = point.slot
        dispersion, liquidity, term, auxiliary = _aux(point, cutoff, closed)
        reason: Literal["ready", "warmup", "missing", "untradable"] = "warmup"
        if point.available_at > cutoff:
            reason = "missing"
        elif not point.tradable or point.volume == 0:
            reason = "untradable"
        elif point.close is None:
            reason = "missing"
        if reason != "warmup" or point.close is None:
            self._history.clear()
            return self._row(point.slot, cutoff, reason, (None,) * len(FEATURES), ())
        price_identity = digest([point.slot, point.available_at, point.close, point.volume])
        self._history.append((point.slot, point.close, point.volume, price_identity))
        evidence = tuple(item[3] for item in self._history)
        if len(self._history) <= self.plan.window:
            return self._row(point.slot, cutoff, reason, (None,) * len(FEATURES), evidence)
        prices = [item[1] for item in self._history]
        returns = [_ratio(b - a, a) for a, b in pairwise(prices)]
        n = len(returns)
        total = sum(returns)
        vol = isqrt(n * sum(r * r for r in returns) - total * total) // n
        peak = max(prices)
        volumes = [item[2] for item in self._history]
        relative_volume = None
        if point.volume is not None and all(x is not None for x in volumes):
            past = sum(x for x in volumes[:-1] if x is not None)
            if past:
                relative_volume = _ratio(point.volume * n, past)
        first = prices[0]
        values = (
            _ratio(point.close - first, first),
            abs(total) // n,
            vol,
            _ratio(peak - point.close, peak),
            dispersion,
            relative_volume,
            liquidity,
            term,
        )
        return self._row(
            point.slot,
            cutoff,
            "ready",
            values,
            (*evidence, digest(auxiliary.to_wire())) if auxiliary is not None else evidence,
        )

    def _row(
        self,
        slot: int,
        cutoff: int,
        status: Literal["ready", "warmup", "missing", "untradable"],
        values: tuple[int | None, ...],
        evidence: tuple[str, ...],
    ) -> FeatureRow:
        return FeatureRow(
            market=self.market.id,
            slot=slot,
            decision_at=cutoff,
            core_status=status,
            values=values,
            input_sha256=digest([LINEAGE, self.market.to_wire(), self.plan.window, cutoff, status, list(evidence)]),
        )
