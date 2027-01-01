"""Trailing market descriptors computed only from rows known at the decision clock."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import pairwise
from math import isqrt
from typing import Annotated, Any, Literal, Self

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Digest, Identifier, Model, inconsistent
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
EXTENDED: Literal["gefi.model.trailing-regime-features.v2"] = "gefi.model.trailing-regime-features.v2"
EXTENDED_FEATURES = (*FEATURES, "reference_correlation_ppm", "term_spread_change_ppm")
FeatureVersion = Literal["gefi.model.trailing-regime-features.v1", "gefi.model.trailing-regime-features.v2"]
Time = Annotated[int, Field(ge=0, le=10**11)]
ObservationValue = Annotated[int, Field(ge=-(10**9), le=10**9)]
Regime = Literal["trend", "range", "volatile"]
CLASSES: tuple[Regime, ...] = ("trend", "range", "volatile")
NO_SNAPSHOT = digest(None)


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


class ReferenceReturn(Model):
    market: Identifier
    source_sha256: Digest
    start_at: Time
    end_at: Time
    return_ppm: ObservationValue

    @model_validator(mode="after")
    def _interval(self) -> Self:
        if self.start_at >= self.end_at:
            raise inconsistent("reference returns require an ordered time interval")
        return self


class Aux(Model):
    available_at: Time
    peer_returns_ppm: Annotated[tuple[ObservationValue, ...], Field(max_length=8)] = ()
    spread_bps: Annotated[int, Field(ge=0, le=10**5)] | None = None
    short_bps: ObservationValue | None = None
    long_bps: ObservationValue | None = None
    reference: ReferenceReturn | None = None
    curve_id: Identifier | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        wire: dict[str, Any] = handler(self)
        if self.reference is None:
            wire.pop("reference", None)
        if self.curve_id is None:
            wire.pop("curve_id", None)
        return wire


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
    extended: Literal[True] | None = None

    @property
    def lineage(self) -> FeatureVersion:
        return EXTENDED if self.extended else LINEAGE

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        wire: dict[str, Any] = handler(self)
        if self.extended is None:
            wire.pop("extended", None)
        return wire


class FeatureRow(Model):
    format: FeatureVersion = LINEAGE
    market: Identifier
    slot: int
    decision_at: Time
    input_sha256: Digest
    core_status: Literal["ready", "warmup", "missing", "untradable"]
    values: Annotated[tuple[int | None, ...], Field(min_length=8, max_length=10)]

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if len(self.values) != len(EXTENDED_FEATURES if self.format == EXTENDED else FEATURES):
            raise inconsistent("feature vector width must match its lineage")
        return self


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


def _correlation(returns: list[int], reference: list[ReferenceReturn | None], market: str) -> int | None:
    observed = [row for row in reference if row is not None]
    if (
        len(observed) != len(returns)
        or observed[0].market == market
        or len({(row.market, row.source_sha256) for row in observed}) != 1
    ):
        return None
    peers = [row.return_ppm for row in observed]
    n = len(returns)
    sum_x, sum_y = sum(returns), sum(peers)
    var_x = n * sum(x * x for x in returns) - sum_x**2
    var_y = n * sum(y * y for y in peers) - sum_y**2
    if not var_x or not var_y:
        return None
    cov = n * sum(x * y for x, y in zip(returns, peers, strict=True)) - sum_x * sum_y
    magnitude = isqrt(cov**2 * PPM**2 // (var_x * var_y))
    return -magnitude if cov < 0 else magnitude


def _term_change(previous: Aux | None, current: Aux | None) -> int | None:
    if (
        previous is None
        or current is None
        or previous.curve_id is None
        or previous.curve_id != current.curve_id
        or previous.short_bps is None
        or previous.long_bps is None
        or current.short_bps is None
        or current.long_bps is None
    ):
        return None
    return 100 * ((current.long_bps - current.short_bps) - (previous.long_bps - previous.short_bps))


@dataclass(frozen=True, slots=True)
class _Observation:
    close: int
    volume: int | None
    price_sha256: str
    aux: Aux | None
    aux_sha256: str
    aligned_reference: ReferenceReturn | None


class Trailing:
    """The stream never looks ahead to repair a late or missing slot."""

    def __init__(self, market: Market, plan: FeaturePlan) -> None:
        if plan.decision_delay_seconds >= market.cadence_seconds:
            raise RegimeError("regime_clock_ambiguous")
        self.market, self.plan = market, plan
        self._last = -1
        self._history: deque[_Observation] = deque(maxlen=plan.window + 1)
        self._width = len(EXTENDED_FEATURES if plan.extended else FEATURES)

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
            return self._row(point.slot, cutoff, reason, (None,) * self._width, ())
        price_identity = digest([point.slot, point.available_at, point.close, point.volume])
        captured = auxiliary if self.plan.extended else None
        snapshot_identity = digest(captured.to_wire()) if captured is not None else NO_SNAPSHOT
        reference = captured.reference if captured is not None else None
        if reference is not None and (reference.start_at, reference.end_at) != (
            closed - self.market.cadence_seconds,
            closed,
        ):
            reference = None
        self._history.append(
            _Observation(point.close, point.volume, price_identity, captured, snapshot_identity, reference)
        )
        evidence = tuple(item.price_sha256 for item in self._history)
        if len(self._history) <= self.plan.window:
            return self._row(point.slot, cutoff, reason, (None,) * self._width, evidence)
        prices = [item.close for item in self._history]
        returns = [_ratio(b - a, a) for a, b in pairwise(prices)]
        n = len(returns)
        total = sum(returns)
        vol = isqrt(n * sum(r * r for r in returns) - total * total) // n
        peak = max(prices)
        volumes = [item.volume for item in self._history]
        relative_volume = None
        if point.volume is not None and all(x is not None for x in volumes):
            past = sum(x for x in volumes[:-1] if x is not None)
            if past:
                relative_volume = _ratio(point.volume * n, past)
        first = prices[0]
        values: tuple[int | None, ...] = (
            _ratio(point.close - first, first),
            abs(total) // n,
            vol,
            _ratio(peak - point.close, peak),
            dispersion,
            relative_volume,
            liquidity,
            term,
        )
        if self.plan.extended:
            trailing = list(self._history)[1:]
            values = (
                *values,
                _correlation(returns, [item.aligned_reference for item in trailing], self.market.id),
                _term_change(trailing[-2].aux, auxiliary),
            )
            # Keep slot positions, including missing snapshots, in the feature commitment.
            evidence = (*evidence, *(item.aux_sha256 for item in trailing))
        elif auxiliary is not None:
            evidence = (*evidence, digest(auxiliary.to_wire()))
        return self._row(point.slot, cutoff, "ready", values, evidence)

    def _row(
        self,
        slot: int,
        cutoff: int,
        status: Literal["ready", "warmup", "missing", "untradable"],
        values: tuple[int | None, ...],
        evidence: tuple[str, ...],
    ) -> FeatureRow:
        return FeatureRow(
            format=self.plan.lineage,
            market=self.market.id,
            slot=slot,
            decision_at=cutoff,
            core_status=status,
            values=values,
            input_sha256=digest(
                [self.plan.lineage, self.market.to_wire(), self.plan.window, cutoff, status, list(evidence)]
            ),
        )
