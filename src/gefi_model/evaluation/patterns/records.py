"""Frozen records for scheduled, point-in-time market observations and pattern events."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from gefi_model.contracts.common import Digest, Identifier, Integration, Model, inconsistent
from gefi_model.evaluation.canonical import digest

Price = Annotated[int, Field(gt=0, le=10**14)]
Quantity = Annotated[int, Field(ge=0, le=10**14)]
Slot = Annotated[int, Field(ge=0, le=10**9)]
Second = Annotated[int, Field(ge=0, le=10**12)]
Bps = Annotated[int, Field(ge=1, le=10_000)]
Direction = Literal["up", "down", "neutral"]
Kind = Literal[
    "trend",
    "range",
    "breakout",
    "confirmed_breakout",
    "false_breakout",
    "drawdown",
    "recovery",
    "price_gap",
    "volume_confirmation",
    "volume_regime_shift",
    "volatility_cluster",
    "double_top",
    "double_bottom",
    "reversal_candidate",
]
BarState = Literal["priced", "missing", "halt", "illiquid", "split", "roll"]
FieldName = Literal["open", "high", "low", "close", "volume"]
Revision = Literal["market-patterns.v1", "market-patterns.v2"]
OHLC: tuple[FieldName, ...] = ("open", "high", "low", "close")
MARKET_ASSETS = ("equity", "fx", "commodity", "rate", "future")


class Market(Model):
    id: Identifier
    asset: Literal["equity", "fx", "commodity", "rate", "future"]
    unit: Identifier
    price_basis: Literal["price", "trade_result", "yield"] = "price"
    step_seconds: Annotated[int, Field(ge=1, le=604800)]
    epoch: Second
    source: Identifier

    def close_time(self, slot: int) -> int:
        return self.epoch + (slot + 1) * self.step_seconds


class Bar(Model):
    market: Identifier
    unit: Identifier
    slot: Slot
    observed_at: Second
    revision: Identifier
    state: BarState = "priced"
    open: Price | None = None
    high: Price | None = None
    low: Price | None = None
    close: Price | None = None
    volume: Quantity | None = None

    @model_validator(mode="after")
    def _quotes(self) -> Self:
        parts = (self.open, self.high, self.low, self.close)
        if self.state == "priced" or any(value is not None for value in parts):
            if self.open is None or self.high is None or self.low is None or self.close is None:
                raise inconsistent("a price bar needs all four OHLC cells")
            if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
                raise inconsistent("OHLC values violate the range")
        return self

    def identity(self) -> str:
        return digest(self.to_wire())


class VolumeShift(Model):
    """Use traded volume as an activity proxy and require consecutive confirmations."""

    reference_bars: Annotated[int, Field(ge=4, le=128)] = 12
    confirmation_bars: Annotated[int, Field(ge=2, le=12)] = 3
    change_percent: Annotated[int, Field(ge=110, le=1000)] = 175


class Rules(Model):
    lookback: Annotated[int, Field(ge=3, le=128)] = 8
    confirmation: Annotated[int, Field(ge=1, le=32)] = 2
    pivot_delay: Annotated[int, Field(ge=1, le=12)] = 2
    pivot_separation: Annotated[int, Field(ge=3, le=128)] = 24
    trend_bps: Bps = 175
    range_bps: Bps = 120
    breakout_bps: Bps = 30
    drawdown_bps: Bps = 350
    gap_bps: Bps = 180
    pivot_similarity_bps: Bps = 120
    reversal_bps: Bps = 250
    volatility_bps: Bps = 200
    volume_percent: Annotated[int, Field(ge=101, le=1000)] = 150
    volume_shift: VolumeShift | None = None

    @model_serializer(mode="wrap")
    def _wire_optional_volume_shift(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        wire: dict[str, Any] = handler(self)
        if self.volume_shift is None:
            wire.pop("volume_shift", None)
        return wire

    @model_validator(mode="after")
    def _windows(self) -> Self:
        if self.pivot_separation <= 2 * self.pivot_delay or self.range_bps >= self.trend_bps:
            raise inconsistent("pivot separation and trend/range thresholds must be distinct")
        return self


class SourceCells(Model):
    slot: Slot
    observed_at: Second
    revision: Identifier
    row_sha256: Digest
    fields: Annotated[tuple[FieldName, ...], Field(min_length=1, max_length=5)]


class Event(Model):
    """Recognition at publication time. It contains neither an outcome label nor a trading decision."""

    format: Literal["gefi.model.market-pattern-event.v1"] = "gefi.model.market-pattern-event.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    detector: Revision = "market-patterns.v1"
    market: Market
    rules: Rules
    kind: Kind
    direction: Direction
    anchor_slot: Slot
    published_slot: Slot
    first_observable_at: Second
    confirmation_delay_bars: Slot
    evidence: Annotated[tuple[SourceCells, ...], Field(min_length=1, max_length=192)]
    level: Price | None
    confidence_basis: Literal["deterministic_threshold", "delayed_confirmation"]
    uncertainty: Literal["rule_and_sampling_dependent"] = "rule_and_sampling_dependent"
    invalidation: Literal[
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

    @model_validator(mode="after")
    def _causal_evidence(self) -> Self:
        slots = tuple(c.slot for c in self.evidence)
        if (
            self.market.price_basis != "price"
            or (self.kind == "volume_regime_shift") != (self.detector == "market-patterns.v2")
            or (self.kind == "volume_regime_shift" and self.rules.volume_shift is None)
            or self.anchor_slot not in slots
            or slots != tuple(sorted(set(slots)))
            or slots[-1] != self.published_slot
            or self.published_slot - self.anchor_slot != self.confirmation_delay_bars
            or max(c.observed_at for c in self.evidence) != self.first_observable_at
            or any(
                not self.market.close_time(c.slot) <= c.observed_at < self.market.close_time(c.slot + 1)
                for c in self.evidence
            )
            or (self.confirmation_delay_bars == 0) != (self.confidence_basis == "deterministic_threshold")
        ):
            raise inconsistent("pattern evidence must precede issue time and support its confirmation delay")
        if self.kind == "volume_regime_shift":
            rule = self.rules.volume_shift
            if (
                rule is None
                or self.direction == "neutral"
                or self.level is not None
                or self.invalidation != "volume_returns_to_reference"
                or self.confirmation_delay_bars != rule.confirmation_bars - 1
                or len(slots) != rule.reference_bars + rule.confirmation_bars
                or self.anchor_slot != slots[rule.reference_bars]
                or slots[-1] - slots[0] + 1 != len(slots)
                or any(cell.fields != ("volume",) for cell in self.evidence)
            ):
                raise inconsistent("volume shifts require the contiguous configured volume and confirmation windows")
        return self

    def identity(self) -> str:
        return digest(self.to_wire())
