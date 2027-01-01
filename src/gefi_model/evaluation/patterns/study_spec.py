"""Frozen synthetic universe, cohort schedule, execution costs and hypothesis search."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from typing import Annotated, Any, Literal, Self

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from gefi_model.contracts.common import Digest, Identifier, Integration, Model, inconsistent, require_unique
from gefi_model.evaluation.canonical import canonical_bytes, digest
from gefi_model.evaluation.patterns.records import Bar, Kind, Market, Rules, Second, Slot

PPM = 1_000_000
YEAR = 365 * 86400
BASELINES = ("no_change", "frequency", "trend", "reversion", "prior_band")
CostRate = Annotated[int, Field(ge=0, le=10_000)]


class Costs(Model):
    fee_bps_per_side: CostRate
    slippage_bps_per_side: CostRate
    financing_bps_yearly: CostRate
    borrow_bps_yearly: CostRate


@dataclass(frozen=True)
class Tape:
    market: Market
    bars: tuple[Bar, ...]


def tape_identity(tape: Tape) -> str:
    chain = hashlib.sha256()
    chain.update(canonical_bytes(tape.market.to_wire()) + b"\n")
    for bar in tape.bars:
        chain.update(canonical_bytes(bar.to_wire()) + b"\n")
    return chain.hexdigest()


class Execution(Model):
    shortable: bool
    unfillable_slots: Annotated[tuple[Slot, ...], Field(max_length=100_000)] = ()

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if any(start >= end for start, end in pairwise(self.unfillable_slots)):
            raise inconsistent("unfillable slots must be strictly increasing")
        return self


class Member(Model):
    market: Market
    tape_sha256: Digest
    first_slot: Slot
    last_slot: Slot
    delisted_at: Slot | None = None
    costs: Costs | None
    execution: Execution | None = None

    @model_validator(mode="after")
    def _active(self) -> Self:
        if self.first_slot >= self.last_slot or (self.delisted_at is not None and self.delisted_at != self.last_slot):
            raise inconsistent("declared listing boundaries must match the tape")
        if self.execution and any(
            not self.first_slot <= slot <= self.last_slot for slot in self.execution.unfillable_slots
        ):
            raise inconsistent("unfillable slot outside the registered listing")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        wire: dict[str, Any] = handler(self)
        if self.execution is None:
            # Keep the canonical digest of a pre-existing, mark-only study.
            wire.pop("execution", None)
        return wire


class Variant(Model):
    id: Identifier
    rules: Rules


class Plan(Model):
    format: Literal["gefi.model.market-pattern-study.v1"] = "gefi.model.market-pattern-study.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    universe: Annotated[tuple[Member, ...], Field(min_length=2, max_length=24)]
    sealed_market: Identifier
    family: Kind
    variants: Annotated[tuple[Variant, ...], Field(min_length=1, max_length=8)]
    tuning_budget: Literal[0] = 0
    target: Literal["open_to_open_direction"] = "open_to_open_direction"
    primary_baseline: Literal["no_change", "frequency", "trend", "reversion", "prior_band"] = "no_change"
    horizons: Annotated[tuple[Annotated[int, Field(ge=1, le=128)], ...], Field(min_length=1, max_length=5)]
    entry_lag: Annotated[int, Field(ge=2, le=32)] = 2
    train_bars: Annotated[int, Field(ge=8, le=100_000)]
    embargo_bars: Annotated[int, Field(ge=1, le=512)]
    first_test: Slot
    stop_test: Slot
    outcome_cutoff: Second
    fold_bars: Annotated[int, Field(ge=8, le=100_000)]
    minimum_train: Annotated[int, Field(ge=2, le=10_000)] = 4
    first_feature_lookback: Annotated[int, Field(ge=2, le=64)] = 4
    block_size: Annotated[int, Field(ge=2, le=64)]
    resamples: Annotated[int, Field(ge=80, le=10_000)]
    seed: int

    @model_validator(mode="after")
    def _registration(self) -> Self:
        require_unique((item.market.id for item in self.universe), "study market")
        require_unique((item.id for item in self.variants), "study variant")
        require_unique((digest(item.rules.to_wire()) for item in self.variants), "study rule set")
        require_unique((str(h) for h in self.horizons), "study horizon")
        if (
            self.sealed_market not in {item.market.id for item in self.universe}
            or any(item.market.price_basis != "price" for item in self.universe)
            or len({(item.market.epoch, item.market.step_seconds) for item in self.universe}) != 1
            or {item.id for item in self.variants} & set(BASELINES)
            or self.stop_test - self.first_test < self.fold_bars * 2
            or (self.stop_test - self.first_test) % self.fold_bars
            or self.first_test < self.train_bars + self.embargo_bars
            or self.outcome_cutoff < self.universe[0].market.close_time(self.stop_test - 1)
            or self.fold_bars < self.stride
            or len(range(self.first_test, self.stop_test, self.fold_bars)) > 64
            or self.resamples < 40 * self.looks
        ):
            raise inconsistent("study plan has an incomplete, incomparable or unregistered cohort")
        return self

    @property
    def stride(self) -> int:
        return self.entry_lag + max(self.horizons) + 1

    @property
    def looks(self) -> int:
        return 2 * (2 * len(self.universe) - 1) * len(self.horizons) * len(self.variants)


def keyed_hash(rows: Iterable[object]) -> str:
    chain = hashlib.sha256()
    for row in rows:
        chain.update(canonical_bytes(row) + b"\n")
    return chain.hexdigest()
