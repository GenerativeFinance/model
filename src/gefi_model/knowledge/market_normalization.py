"""Approved quotation conventions and point-in-time comparisons over #258 market receipts."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Digest, Identifier, Integration, Model, inconsistent, parse_timestamp
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.market import MarketStore
from gefi_model.knowledge.market_records import (
    Currency,
    Dividend,
    MarketReceipt,
    MarketSeries,
    MarketValue,
    MarketWindow,
    Roll,
    SelectedRecord,
    Split,
    inverse_fx,
)
from gefi_model.knowledge.policy import Refused, require

Quote = Literal[
    "equity_price",
    "equity_index",
    "fx_spot",
    "bond_price",
    "yield",
    "credit_spread",
    "commodity_spot",
    "future_contract",
    "future_continuous",
    "digital_spot",
]
Operation = Literal["compare", "return", "change", "spread"]
Status = Literal["compare", "normalize", "explain_only", "refuse"]
_ASSET: Mapping[Quote, str] = {
    "equity_price": "equity",
    "equity_index": "equity",
    "fx_spot": "fx",
    "bond_price": "rate",
    "yield": "rate",
    "credit_spread": "rate",
    "commodity_spot": "commodity",
    "future_contract": "future",
    "future_continuous": "future",
    "digital_spot": "commodity",
}
_RATES = frozenset({"yield", "credit_spread"})
_PRICES = frozenset({"equity_price", "commodity_spot", "future_contract", "digital_spot"})


class Convention(Model):
    format: Literal["gefi.market-convention.v1"] = "gefi.market-convention.v1"
    id: Identifier
    revision: Identifier
    series_sha256: Digest
    venue: Identifier
    exposure: Identifier
    quote: Quote
    currency: Currency | None = None
    purchasing_power: Literal["nominal", "real"] = "nominal"
    real_base_sha256: Digest | None = None
    tenor: Identifier | None = None
    day_count: Literal["actual_360", "actual_365", "actual_actual", "30_360"] | None = None
    compounding: Literal["simple", "annual", "semiannual", "continuous"] | None = None
    contract_month: Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$(?!\n)")] | None = None
    roll_rule: Literal["none", "difference_back_adjusted", "ratio_back_adjusted"] = "none"

    @model_validator(mode="after")
    def _meaning(self) -> Self:
        fixed_income = self.quote in (*_RATES, "bond_price")
        if (self.purchasing_power == "real") != (self.real_base_sha256 is not None):
            raise inconsistent("real prices require an exact deflation basis")
        if any((value is not None) != fixed_income for value in (self.tenor, self.day_count, self.compounding)):
            raise inconsistent("fixed income conventions require tenor, day count and compounding")
        if (self.quote == "future_contract") != (self.contract_month is not None):
            raise inconsistent("an individual future requires a contract month")
        if (self.quote == "future_continuous") != (self.roll_rule != "none"):
            raise inconsistent("a continuous future requires an explicit roll convention")
        if (self.quote in (*_PRICES, "bond_price", "equity_index", "future_continuous")) != (self.currency is not None):
            raise inconsistent("prices must declare settlement currency; FX directions belong to the series")
        if self.tenor and not re.fullmatch(r"[1-9][0-9]{0,2}[DWMY]", self.tenor):
            raise inconsistent("fixed income tenor must be an explicit duration")
        return self

    def identity(self) -> str:
        return digest(self.to_wire())


class ConventionRegistry:
    """Only operator-supplied, exact reviewed convention digests can be resolved."""

    def __init__(self, entries: tuple[Convention, ...], reviewed: Mapping[tuple[str, str], str]) -> None:
        self._entries = {(row.id, row.revision): row for row in entries}
        require(len(self._entries) == len(entries), "market_convention_duplicate")
        self._reviewed = dict(reviewed)

    def approved(self, ref: tuple[str, str], series: MarketSeries) -> Convention:
        row = self._entries.get(ref)
        if row is None:
            raise Refused("market_convention_unavailable")
        require(self._reviewed.get(ref) == row.identity(), "market_convention_unavailable")
        require(
            row.series_sha256 == series.identity() and _ASSET[row.quote] == series.asset and row.tenor == series.tenor,
            "market_convention_mismatch",
        )
        if row.quote in _RATES:
            require(series.unit in {"percent", "basis_points"}, "market_rate_unit_unsupported")
        if row.quote in _PRICES or row.quote == "future_continuous":
            require(
                series.unit.partition("/")[0] == row.currency
                and (series.asset in {"commodity", "future"} or series.unit in {row.currency, f"{row.currency}/share"}),
                "market_convention_mismatch",
            )
        if row.quote == "equity_index":
            require(series.basis == "total_return" and series.unit == "index", "market_convention_mismatch")
        if row.quote == "bond_price":
            require(series.unit == "percent_of_par", "market_convention_mismatch")
        if row.quote == "digital_spot":
            require(
                set(series.calendar.weekdays) == set(range(7)) and not series.calendar.holidays,
                "market_convention_mismatch",
            )
        if row.quote in {"future_contract", "future_continuous"}:
            require(
                series.basis == ("raw" if row.quote == "future_contract" else "roll_adjusted"),
                "market_convention_mismatch",
            )
        return row


@dataclass(frozen=True, slots=True)
class Mark:
    day: date
    close: str
    amount: Fraction | None
    available_at: str
    original: SelectedRecord | None = None


@dataclass(frozen=True, slots=True)
class Aligned:
    day: date
    left: Mark | None
    right: Mark | None
    issue: str | None

    @property
    def available_at(self) -> str | None:
        stamps = [mark.available_at for mark in (self.left, self.right) if mark is not None]
        return max(stamps) if stamps else None


@dataclass(frozen=True, slots=True)
class ComparisonRow:
    inputs: Aligned
    left: Fraction | None = None
    right: Fraction | None = None
    fx: Mark | None = None
    issue: str | None = None

    @property
    def available_at(self) -> str | None:
        return max(filter(None, (self.inputs.available_at, self.fx.available_at if self.fx else None)), default=None)


@dataclass(frozen=True)
class Comparison:
    status: Status
    reason: str | None
    operation: Operation
    unit: str | None = None
    rows: tuple[ComparisonRow, ...] = ()
    result: tuple[Fraction, ...] = ()
    conventions: tuple[str, ...] = ()
    receipts: tuple[MarketReceipt, ...] = ()
    return_basis: tuple[str, str] | None = None
    integration: Integration = Integration.MOCK


def _skew(left: str, right: str) -> float:
    return abs((parse_timestamp(left) - parse_timestamp(right)).total_seconds()) if left != right else 0


def align(
    left: Iterator[Mark],
    right: Iterator[Mark],
    *,
    max_skew: int = 0,
    max_mark_delay: int | None = None,
) -> Iterator[Aligned]:
    """Merge sorted unique local session dates, reporting gaps without filling them."""
    require(type(max_skew) is int and 0 <= max_skew <= 21_600, "market_close_skew_invalid")
    require(
        max_mark_delay is None or (type(max_mark_delay) is int and 0 <= max_mark_delay <= 2_678_400),
        "market_mark_delay_invalid",
    )
    a, b = next(left, None), next(right, None)
    previous: date | None = None
    while a is not None or b is not None:
        if a is not None and (b is None or a.day < b.day):
            row = Aligned(a.day, a, None, "right_session_missing")
            a = next(left, None)
        elif b is not None and (a is None or b.day < a.day):
            row = Aligned(b.day, None, b, "left_session_missing")
            b = next(right, None)
        elif a is not None and b is not None:
            issue = None
            if a.amount is None or b.amount is None:
                issue = "reported_value_missing"
            elif _skew(a.close, b.close) > max_skew:
                issue = "nonoverlapping_closes"
            elif max_mark_delay is not None:
                expired = (
                    _skew(a.available_at, a.close) > max_mark_delay,
                    _skew(b.available_at, b.close) > max_mark_delay,
                )
                issue = {
                    (True, True): "stale_both_marks",
                    (True, False): "stale_left_mark",
                    (False, True): "stale_right_mark",
                }.get(expired)
            row = Aligned(a.day, a, b, issue)
            a, b = next(left, None), next(right, None)
        else:
            break
        require(previous is None or row.day > previous, "market_session_order_invalid")
        previous = row.day
        yield row


def _marks(window: MarketWindow, *, invert: bool = False) -> Iterator[Mark]:
    series = window.series
    records = {
        item.record.effective_on: item for item in window.records if isinstance(item.record.payload, MarketValue)
    }
    for label in sorted(records.keys() | set(window.missing_sessions)):
        day = date.fromisoformat(label)
        close = series.calendar.close(day)
        if close is None or close > window.receipt.request.cutoff:
            raise Refused("market_session_not_available")
        item = records.get(label)
        if item is None:
            yield Mark(day, close, None, close)
        else:
            record = item.record
            value = record.payload
            if not isinstance(value, MarketValue):
                raise Refused("market_value_expected")
            amount = None
            if value.amount is not None:
                amount = inverse_fx(series, value)[0] if invert else Fraction(value.amount)
            when = max(close, item.usable_from(series))
            require(when <= window.receipt.request.cutoff, "market_mark_not_available")
            yield Mark(day, close, amount, when, item)


def _authorize(receipts: tuple[MarketReceipt, ...], access: Access) -> None:
    first = receipts[0]
    require("market:compare" in access.clearances, "market_comparison_not_permitted")
    require(
        first.request.mode == "as_received"
        and first.request.simulation == "observed"
        and first.request.role != "target"
        and first.request.use in {"computation", "research"}
        and first.request.resolution == "intraday",
        "market_comparison_requires_received_marks",
    )
    require(
        all(
            (receipt.tenant, receipt.project, receipt.request, receipt.integration)
            == (access.tenant, first.project, first.request, first.integration)
            for receipt in receipts
        ),
        "market_window_scope_mismatch",
    )


def _tenor_units(tenor: str) -> tuple[str, int]:
    """Compare exact day/week or month/year units without assuming a month has a fixed day count."""
    unit, scale = {"D": ("days", 1), "W": ("days", 7), "M": ("months", 1), "Y": ("months", 12)}[tenor[-1]]
    return unit, int(tenor[:-1]) * scale


def _incompatible(
    a: MarketWindow, b: MarketWindow, left: Convention, right: Convention, operation: Operation
) -> tuple[Status, str] | None:
    if left.purchasing_power != right.purchasing_power:
        return "refuse", "nominal_real_mismatch"
    if set(a.series.calendar.weekdays) != set(b.series.calendar.weekdays):
        return "refuse", "market_calendars_incompatible"
    if left.quote != right.quote:
        return "explain_only", "incommensurate_quote_kinds"
    if (left.day_count, left.compounding) != (right.day_count, right.compounding):
        return "explain_only", "fixed_income_basis_differs"
    term_spread = operation == "spread" and left.quote == "yield"
    if term_spread:
        if (left.venue, left.exposure, a.series.provider, a.series.geography) != (
            right.venue,
            right.exposure,
            b.series.provider,
            b.series.geography,
        ):
            return "refuse", "yield_curves_differ"
        first, second = _tenor_units(left.tenor or ""), _tenor_units(right.tenor or "")
        if first[0] != second[0] or first[1] == second[1]:
            return "refuse", "yield_spread_requires_distinct_comparable_tenors"
    elif left.tenor != right.tenor:
        return "explain_only", "fixed_income_basis_differs"
    if a.series.basis != b.series.basis or left.roll_rule != right.roll_rule:
        return "explain_only", "return_basis_differs"
    if left.quote == "future_contract":
        if left.exposure != right.exposure:
            return "refuse", "futures_exposure_differs"
        if left.contract_month != right.contract_month and operation != "spread":
            return "explain_only", "futures_maturities_differ"
    if (
        operation == "spread"
        and not term_spread
        and (left.quote != "future_contract" or left.contract_month == right.contract_month)
    ):
        return "refuse", "spread_requires_distinct_contracts"
    if left.quote == "future_continuous" and operation != "compare":
        return "explain_only", "continuous_series_is_not_investable"
    if operation == "return" and left.quote == "future_contract":
        return "explain_only", "futures_return_requires_settlement_and_capital_basis"
    if operation == "return" and left.quote in (*_RATES, "bond_price"):
        return "explain_only", "yield_or_clean_price_is_not_total_return"
    return None


def _unit(a: MarketWindow, left: Convention) -> str:
    if left.quote in _RATES:
        return "basis_points"
    return a.series.unit


def _factor(window: MarketWindow, convention: Convention) -> Fraction:
    return Fraction(100) if convention.quote in _RATES and window.series.unit == "percent" else Fraction(1)


def _same_price_form(left: str, right: str, a: Convention, b: Convention) -> bool:
    if a.currency is not None and b.currency is not None and a.currency != b.currency and a.quote != "equity_index":
        return left.partition("/")[2] == right.partition("/")[2]
    return left == right or a.quote in (*_RATES, "fx_spot")


def compare(
    store: MarketStore,
    access: Access,
    registry: ConventionRegistry,
    left: MarketReceipt,
    right: MarketReceipt,
    *,
    left_convention: tuple[str, str],
    right_convention: tuple[str, str],
    operation: Operation = "compare",
    max_close_skew: int = 0,
    max_mark_delay: int | None = None,
    fx: MarketReceipt | None = None,
    fx_convention: tuple[str, str] | None = None,
) -> Comparison:
    """Resolve and normalize two windows under one explicit decision cutoff."""
    require(operation in {"compare", "return", "change", "spread"}, "market_operation_invalid")
    require((fx is None) == (fx_convention is None), "market_fx_convention_missing")
    receipts = (left, right) if fx is None else (left, right, fx)
    _authorize(receipts, access)
    windows = store.open_comparison(access, receipts)
    a, b = windows[:2]
    ac = registry.approved(left_convention, a.series)
    bc = registry.approved(right_convention, b.series)
    conversion = registry.approved(fx_convention, windows[2].series) if fx_convention is not None else None
    proofs = tuple(row.identity() for row in (ac, bc, conversion) if row is not None)

    def blocked(state: Status, code: str) -> Comparison:
        return Comparison(
            state,
            code,
            operation,
            conventions=proofs,
            receipts=receipts,
            return_basis=(a.series.basis, b.series.basis),
            integration=left.integration,
        )

    if mismatch := _incompatible(a, b, ac, bc, operation):
        return blocked(*mismatch)
    if not _same_price_form(a.series.unit, b.series.unit, ac, bc):
        return blocked("refuse", "market_units_incompatible")
    if ac.purchasing_power == "real" and ac.real_base_sha256 != bc.real_base_sha256:
        return blocked("explain_only", "real_price_bases_differ")
    if ac.quote in {"commodity_spot", "future_continuous"} and ac.exposure != bc.exposure:
        return blocked("explain_only", "economic_exposures_differ")

    invert = False
    if ac.quote == "fx_spot":
        pair = (a.series.base_currency, a.series.quote_currency)
        other = (b.series.base_currency, b.series.quote_currency)
        if pair not in (other, other[::-1]):
            return blocked("refuse", "fx_pairs_incompatible")
        invert = pair != other

    needs_fx = ac.currency != bc.currency
    fx_marks: dict[date, Mark] = {}
    if needs_fx and (ac.purchasing_power == "real" or ac.quote in {"equity_index", "bond_price"}):
        return blocked("explain_only", "currency_transform_unsupported")
    if needs_fx and conversion is None:
        return blocked("refuse", "fx_conversion_missing")
    if conversion is not None:
        mark_series = windows[2].series
        direction = (mark_series.base_currency, mark_series.quote_currency)
        wanted = (bc.currency, ac.currency)
        if not needs_fx or conversion.quote != "fx_spot" or wanted not in (direction, direction[::-1]):
            return blocked("refuse", "fx_conversion_pair_mismatch")
        fx_marks = {mark.day: mark for mark in _marks(windows[2], invert=direction != wanted)}

    rows = tuple(
        _normalize_row(row, a, b, ac, bc, needs_fx, fx_marks, max_close_skew, max_mark_delay)
        for row in align(_marks(a), _marks(b, invert=invert), max_skew=max_close_skew, max_mark_delay=max_mark_delay)
    )
    good = tuple(row for row in rows if row.issue is None)
    level_unit = _unit(a, ac)
    normalized = invert or needs_fx or (ac.quote in _RATES and any(w.series.unit == "percent" for w in (a, b)))
    status: Status = "normalize" if normalized else "compare"
    result: tuple[Fraction, ...] = ()
    reason = None
    if not good:
        status, reason = "refuse", "no_aligned_marks"
    elif operation == "spread":
        result = tuple(row.left - row.right for row in good if row.left is not None and row.right is not None)
    elif operation in {"return", "change"}:
        result, reason = _endpoints(good, len(rows), operation, a, b)
        if operation == "return":
            level_unit = "ratio"
        if reason is not None:
            status = "explain_only"
    return Comparison(
        status,
        reason,
        operation,
        level_unit,
        rows,
        result,
        proofs,
        receipts,
        (a.series.basis, b.series.basis),
        left.integration,
    )


def _normalize_row(
    row: Aligned,
    a: MarketWindow,
    b: MarketWindow,
    ac: Convention,
    bc: Convention,
    conversion: bool,
    fx: Mapping[date, Mark],
    skew: int,
    max_mark_delay: int | None,
) -> ComparisonRow:
    if row.issue:
        return ComparisonRow(row, issue=row.issue)
    if row.left is None or row.right is None or row.left.amount is None or row.right.amount is None:
        return ComparisonRow(row, issue="reported_value_missing")
    left = row.left.amount * _factor(a, ac)
    right = row.right.amount * _factor(b, bc)
    if not conversion:
        return ComparisonRow(row, left, right)
    mark = fx.get(row.day)
    if mark is None or mark.amount is None:
        return ComparisonRow(row, fx=mark, issue="fx_mark_missing")
    if _skew(row.right.close, mark.close) > skew or _skew(row.left.close, mark.close) > skew:
        return ComparisonRow(row, fx=mark, issue="fx_close_nonoverlapping")
    if max_mark_delay is not None and _skew(mark.available_at, mark.close) > max_mark_delay:
        return ComparisonRow(row, fx=mark, issue="stale_fx_mark")
    return ComparisonRow(row, left, right * mark.amount, mark)


def _endpoints(
    good: tuple[ComparisonRow, ...],
    expected: int,
    operation: Operation,
    a: MarketWindow,
    b: MarketWindow,
) -> tuple[tuple[Fraction, ...], str | None]:
    if len(good) < 2 or len(good) != expected:
        return (), "comparison_window_has_gaps"
    for window, marks in ((a, (row.inputs.left for row in good)), (b, (row.inputs.right for row in good))):
        if window.series.basis == "split_adjusted":
            horizons = {
                mark.original.record.payload.adjusted_through
                for mark in marks
                if mark is not None
                and mark.original is not None
                and isinstance(mark.original.record.payload, MarketValue)
            }
            if len(horizons) != 1 or None in horizons:
                return (), "split_adjustment_basis_differs"
    first, last = good[0], good[-1]
    dates = first.inputs.day.isoformat(), last.inputs.day.isoformat()
    for window in (a, b):
        for item in window.records:
            event = item.record.payload
            if dates[0] < item.record.effective_on <= dates[1]:
                if isinstance(event, Roll):
                    return (), "roll_gap_is_not_spot_move"
                if isinstance(event, Split) and window.series.basis == "raw":
                    return (), "split_requires_adjusted_marks"
                if operation == "return" and isinstance(event, Dividend) and window.series.basis != "total_return":
                    return (), "dividend_requires_total_return_marks"
    start, finish = (first.left, first.right), (last.left, last.right)
    pairs = [(old, new) for old, new in zip(start, finish, strict=True) if old is not None and new is not None]
    if operation == "change":
        return tuple(new - old for old, new in pairs), None
    if any((row.left or 0) <= 0 or (row.right or 0) <= 0 for row in good):
        return (), "return_requires_positive_marks"
    return tuple(new / old - 1 for old, new in pairs), None
