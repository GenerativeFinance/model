"""Golden synthetic comparisons replay the point-in-time store through approved conventions."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from typing import Any

from knowledge.market_cases import ACCESS, MarketDesk, ask, quote, series
from knowledge_support import refuses

from gefi_model.knowledge.market_normalization import (
    Comparison,
    Convention,
    ConventionRegistry,
    Operation,
    Quote,
    compare,
)
from gefi_model.knowledge.market_records import MarketCalendar, MarketRecord, MarketSeries, MarketValue, Roll, Split

FRIDAY = "2026-03-06"
MONDAY = "2026-03-09"
RECEIVED = "2026-03-09T22:00:00Z"
CUTOFF = "2026-03-10T00:00:00Z"
NOW = "2026-03-12T00:00:00Z"
COMPARE = replace(ACCESS, clearances=ACCESS.clearances | {"market:compare"})
UTC_CLOSE = MarketCalendar(calendar_id="synthetic", revision="v1", timezone="UTC", closes_at="16:00")
LEFT = ("left", "v1")
RIGHT = ("right", "v1")
FX_REF = ("fx", "v1")


def market(name: str, **changes: Any) -> MarketSeries:
    return series(series_id=name, **({"calendar": UTC_CLOSE} | changes))


def rules(name: str, spec: MarketSeries, kind: Quote, **fields: Any) -> Convention:
    return Convention(
        id=name,
        revision="v1",
        series_sha256=spec.identity(),
        venue="synthetic-venue",
        quote=kind,
        exposure=fields.pop("exposure", spec.instrument),
        **fields,
    )


def registry(*values: Convention) -> ConventionRegistry:
    return ConventionRegistry(values, {(row.id, row.revision): row.identity() for row in values})


def prices(desk: MarketDesk, spec: MarketSeries, a: str, b: str | None, *events: MarketRecord) -> None:
    adjusted_through = MONDAY + "T18:00:00Z" if spec.basis != "raw" else None
    first = quote(spec, FRIDAY, a, published=MONDAY + "T20:00:00Z", adjusted_through=adjusted_through)
    rest = (
        (quote(spec, MONDAY, b, published=MONDAY + "T20:00:00Z", adjusted_through=adjusted_through),)
        if b is not None
        else ()
    )
    desk.add(spec.series_id, spec, first, *rest, *events, at=RECEIVED)


def exercise(
    desk: MarketDesk,
    a: MarketSeries,
    b: MarketSeries,
    left: Convention,
    right: Convention,
    operation: Operation = "compare",
    **options: Any,
) -> Comparison:
    desk.clock.now = NOW
    request = ask(start=FRIDAY, end=MONDAY, cutoff=CUTOFF)
    access = options.pop("access", COMPARE)
    first = desk.market.select(COMPARE, a.series_id, request).receipt
    second = desk.market.select(COMPARE, b.series_id, request).receipt
    return compare(
        desk.market,
        access,
        options.pop("conventions", registry(left, right)),
        first,
        second,
        left_convention=LEFT,
        right_convention=RIGHT,
        operation=operation,
        **options,
    )


def test_split_keeps_adjusted_return_flat_and_raw_series_explains_the_event() -> None:
    desk = MarketDesk()
    raw = market("raw")
    adjusted = market("adjusted", basis="split_adjusted")
    baseline = market("baseline", basis="split_adjusted", instrument="SYN-COMP")
    split = MarketRecord(
        effective_on=MONDAY,
        published_at=MONDAY + "T12:00:00Z",
        vintage="split",
        payload=Split(old_shares=1, new_shares=2),
    )
    prices(desk, raw, "100", "50", split)
    prices(desk, adjusted, "50", "50")
    prices(desk, baseline, "60", "60")
    raw_case = exercise(
        desk,
        raw,
        raw,
        rules("left", raw, "equity_price", currency="USD"),
        rules("right", raw, "equity_price", currency="USD"),
        "return",
    )
    assert (raw_case.status, raw_case.reason) == ("explain_only", "split_requires_adjusted_marks")
    assert raw_case.rows[0].inputs.left is not None
    assert raw_case.rows[0].inputs.left.amount == 100
    adjusted_case = exercise(
        desk,
        adjusted,
        baseline,
        rules("left", adjusted, "equity_price", currency="USD"),
        rules("right", baseline, "equity_price", currency="USD"),
        "return",
    )
    assert adjusted_case.status == "compare"
    assert adjusted_case.result == (Fraction(0), Fraction(0))
    assert len(adjusted_case.rows) == 2  # Weekend is absent, never filled.
    total = market("total-index", basis="total_return", unit="index")
    comparator_index = market("comparison-index", basis="total_return", unit="index", instrument="SYN-COMP")
    # Use a fresh desk to keep source receipt clocks monotone.
    second = MarketDesk()
    prices(second, total, "98.00", "100.45")
    prices(second, comparator_index, "100", "101")
    gains = exercise(
        second,
        total,
        comparator_index,
        rules("left", total, "equity_index", currency="USD"),
        rules("right", comparator_index, "equity_index", currency="USD"),
        "return",
    )
    assert gains.result == (Fraction(1, 40), Fraction(1, 100))


def test_inverse_fx_returns_are_nonlinear() -> None:
    desk = MarketDesk()
    direct = market("eur-usd", asset="fx", unit="USD/EUR", base_currency="EUR", quote_currency="USD")
    reverse = market("usd-eur", asset="fx", unit="EUR/USD", base_currency="USD", quote_currency="EUR")
    prices(desk, direct, "1.25", "2")
    prices(desk, reverse, "0.8", "0.5")
    forward = exercise(
        desk, direct, reverse, rules("left", direct, "fx_spot"), rules("right", reverse, "fx_spot"), "return"
    )
    inverse = exercise(
        desk, reverse, direct, rules("left", reverse, "fx_spot"), rules("right", direct, "fx_spot"), "return"
    )
    assert forward.status == inverse.status == "normalize"
    assert forward.result == (Fraction(3, 5), Fraction(3, 5))
    assert inverse.result == (Fraction(-3, 8), Fraction(-3, 8))
    assert inverse.rows[0].right == Fraction(4, 5)


def test_yield_normalizes_units_and_refuses_bond_return_semantics() -> None:
    desk = MarketDesk()
    percent = market("yield-percent", asset="rate", unit="percent", tenor="10Y")
    bps = market("yield-bps", asset="rate", unit="basis_points", tenor="10Y", provider="other-provider")
    bond = market("bond-price", asset="rate", unit="percent_of_par", tenor="10Y", metric="clean_price")
    prices(desk, percent, "1.8", "2.0")
    prices(desk, bps, "180", "200")
    prices(desk, bond, "105", "102")
    fixed = {"tenor": "10Y", "day_count": "actual_actual", "compounding": "semiannual"}
    left = rules("left", percent, "yield", **fixed)
    same = exercise(desk, percent, bps, left, rules("right", bps, "yield", **fixed), "change")
    assert (same.status, same.unit, same.result) == ("normalize", "basis_points", (Fraction(20), Fraction(20)))
    claim = exercise(desk, percent, bond, left, rules("right", bond, "bond_price", currency="USD", **fixed), "return")
    assert (claim.status, claim.result) == ("explain_only", ())


def test_negative_futures_prices_spreads_and_roll_boundary() -> None:
    desk = MarketDesk()
    jan = market("front", asset="future", unit="USD/bbl")
    feb = market("next", asset="future", unit="USD/bbl", instrument="SYN-OIL-NEXT")
    continuous = market("continuous", asset="future", unit="USD/bbl", basis="roll_adjusted")
    roll = MarketRecord(
        effective_on=MONDAY,
        published_at=MONDAY + "T12:00:00Z",
        vintage="roll",
        payload=Roll(outgoing="front", incoming="next"),
    )
    prices(desk, jan, "-20", "-15", roll)
    prices(desk, feb, "25", "26")
    prices(desk, continuous, "24", "25")
    front = rules("left", jan, "future_contract", currency="USD", contract_month="2026-03", exposure="synthetic-oil")
    back = rules("right", feb, "future_contract", currency="USD", contract_month="2026-04", exposure="synthetic-oil")
    spread = exercise(desk, jan, feb, front, back, "spread")
    assert spread.result == (Fraction(-45), Fraction(-41))
    move = exercise(
        desk,
        jan,
        jan,
        front,
        rules("right", jan, "future_contract", currency="USD", contract_month="2026-03", exposure="synthetic-oil"),
        "change",
    )
    assert (move.status, move.reason) == ("explain_only", "roll_gap_is_not_spot_move")
    investment_return = exercise(desk, jan, jan, front, front.model_copy(update={"id": "right"}), "return")
    assert investment_return.reason == "futures_return_requires_settlement_and_capital_basis"
    conflated = exercise(
        desk,
        jan,
        continuous,
        front,
        rules("right", continuous, "future_continuous", currency="USD", roll_rule="difference_back_adjusted"),
    )
    assert conflated.status == "explain_only"


def test_fx_leg_and_missing_mark_are_never_inferred() -> None:
    desk = MarketDesk()
    usd = market("usd")
    eur = market("eur", unit="EUR", instrument="SYN-GBP")
    fx = market("eur-usd", asset="fx", unit="USD/EUR", base_currency="EUR", quote_currency="USD")
    prices(desk, usd, "100", "120")
    prices(desk, eur, "80", "80")
    prices(desk, fx, "1.25", None)
    a, b = rules("left", usd, "equity_price", currency="USD"), rules("right", eur, "equity_price", currency="EUR")
    absent = exercise(desk, usd, eur, a, b)
    assert (absent.status, absent.reason) == ("refuse", "fx_conversion_missing")
    converter = rules("fx", fx, "fx_spot")
    acquired = desk.market.select(COMPARE, fx.series_id, ask(start=FRIDAY, end=MONDAY, cutoff=CUTOFF))
    converted = exercise(
        desk, usd, eur, a, b, fx=acquired.receipt, fx_convention=FX_REF, conventions=registry(a, b, converter)
    )
    assert converted.status == "normalize"
    assert converted.rows[0].right == 100
    assert converted.rows[1].issue == "fx_mark_missing"
    assert converted.rows[1].right is None


def test_holidays_hours_approval_and_revoked_windows() -> None:
    desk = MarketDesk()
    a = market("daily")
    b = market("closed-monday", calendar=UTC_CLOSE.model_copy(update={"revision": "holiday-v1", "holidays": (MONDAY,)}))
    c = market("afternoon", calendar=UTC_CLOSE.model_copy(update={"revision": "late-v1", "closes_at": "18:00"}))
    d = market(
        "digital",
        asset="commodity",
        unit="USD/coin",
        calendar=UTC_CLOSE.model_copy(update={"weekdays": tuple(range(7))}),
    )
    prices(desk, a, "10", "20")
    prices(desk, b, "10", None)
    prices(desk, c, "10", "20")
    prices(desk, d, "10", "20")
    left = rules("left", a, "equity_price", currency="USD")
    right = rules("right", b, "equity_price", currency="USD")
    holiday = exercise(desk, a, b, left, right, "return")
    assert holiday.reason == "comparison_window_has_gaps"
    assert holiday.rows[1].issue == "right_session_missing"
    nonoverlap = exercise(desk, a, c, left, rules("right", c, "equity_price", currency="USD"))
    assert nonoverlap.status == "refuse"
    assert all(row.issue == "nonoverlapping_closes" for row in nonoverlap.rows)
    different = exercise(desk, a, d, left, rules("right", d, "digital_spot", currency="USD"))
    assert different.reason == "market_calendars_incompatible"
    limited = replace(COMPARE, clearances=COMPARE.clearances - {"market:compare"})
    refuses("market_comparison_not_permitted", exercise, desk, a, b, left, right, access=limited)
    refuses(
        "market_convention_unavailable",
        exercise,
        desk,
        a,
        b,
        left,
        right,
        conventions=ConventionRegistry((left, right), {}),
    )
    request = ask(start=FRIDAY, end=MONDAY, cutoff=CUTOFF)
    first = desk.market.select(COMPARE, a.series_id, request).receipt
    second = desk.market.select(COMPARE, b.series_id, request).receipt
    desk.research.revoke("source:closed-monday", actor="rights-officer", reason="withdrawn")
    refuses(
        "source_revoked",
        compare,
        desk.market,
        COMPARE,
        registry(left, right),
        first,
        second,
        left_convention=LEFT,
        right_convention=RIGHT,
    )


def test_stale_marks_and_later_revisions_preserve_the_original_cutoff() -> None:
    desk = MarketDesk()
    a, b = market("first-close"), market("second-close", instrument="SYN-COMP")
    prices(desk, a, "10", "20")
    prices(desk, b, "10", "30")
    later = "2026-03-11T01:00:00Z"
    revision = quote(a, MONDAY, "999", published=later, vintage="corrected", revision=2)
    desk.add("late-correction", a, revision, at=later)
    left = rules("left", a, "equity_price", currency="USD")
    right = rules("right", b, "equity_price", currency="USD")
    result = exercise(desk, a, b, left, right, max_mark_delay=24 * 3600)
    assert result.rows[0].issue == "stale_both_marks"
    assert result.rows[1].left == 20
    first = result.rows[1].inputs.left
    assert first is not None
    assert first.original is not None
    assert first.original.record.vintage != "corrected"
    latest = desk.market.select(COMPARE, a.series_id, ask(start=MONDAY, end=MONDAY, cutoff="2026-03-11T12:00:00Z"))
    payload = latest.records[0].record.payload
    assert isinstance(payload, MarketValue)
    assert payload.amount == "999"
    refuses("market_window_scope_mismatch", exercise, desk, a, b, left, right, access=replace(COMPARE, tenant="else"))


def test_explicit_credit_spread_and_seven_day_conventions() -> None:
    desk = MarketDesk()
    a = market("credit-a", asset="rate", unit="percent", tenor="5Y", instrument="SYN-BANK-A")
    b = market("credit-b", asset="rate", unit="basis_points", tenor="5Y", instrument="SYN-BANK-B")
    prices(desk, a, "1.25", "1.5")
    prices(desk, b, "150", "147")
    terms = {"tenor": "5Y", "day_count": "actual_365", "compounding": "annual"}
    left = rules("left", a, "credit_spread", **terms)
    right = rules("right", b, "credit_spread", **terms)
    spreads = exercise(desk, a, b, left, right, "change")
    assert (spreads.status, spreads.unit, spreads.result) == ("normalize", "basis_points", (Fraction(25), Fraction(-3)))
    real = rules("right", b, "credit_spread", purchasing_power="real", real_base_sha256="b" * 64, **terms)
    assert exercise(desk, a, b, left, real).reason == "nominal_real_mismatch"

    weekend = MarketDesk()
    calendar = UTC_CLOSE.model_copy(update={"weekdays": tuple(range(7))})
    c = market("coin-a", asset="commodity", unit="USD/coin", calendar=calendar, instrument="SYN-COIN-A")
    d = market("coin-b", asset="commodity", unit="USD/coin", calendar=calendar, instrument="SYN-COIN-B")
    for spec in (c, d):
        weekend.add(
            spec.series_id,
            spec,
            *(quote(spec, f"2026-03-0{day}", str(day)) for day in range(6, 10)),
            at=RECEIVED,
        )
    result = exercise(
        weekend,
        c,
        d,
        rules("left", c, "digital_spot", currency="USD"),
        rules("right", d, "digital_spot", currency="USD"),
    )
    assert result.status == "compare"
    assert [row.inputs.day.day for row in result.rows] == [6, 7, 8, 9]


def test_mark_availability_includes_independent_admission() -> None:
    desk = MarketDesk()
    left = market("earlier")
    right = market("review-later", instrument="SYN-COMP")
    prices(desk, left, "10", "20")
    desk.market.define(ACCESS, right)
    raw = desk.raw(
        right,
        quote(right, FRIDAY, "10", published="2026-03-06T16:01:00Z"),
        quote(right, MONDAY, "20", published="2026-03-09T16:01:00Z"),
    )
    batch, seal = desk.stage("independent-admission", right, raw, at=RECEIVED)
    admitted = "2026-03-09T23:15:00Z"
    desk.clock.now = admitted
    desk.market.decide(replace(ACCESS, principal="reviewer"), batch, admit=True, content_sha256=seal)
    a, b = rules("left", left, "equity_price", currency="USD"), rules("right", right, "equity_price", currency="USD")
    result = exercise(desk, left, right, a, b)
    assert result.rows[1].available_at == admitted
    simulated_input = result.receipts[0].model_copy(
        update={"request": result.receipts[0].request.model_copy(update={"simulation": "simulated"})}
    )
    refuses(
        "market_comparison_requires_received_marks",
        compare,
        desk.market,
        COMPARE,
        registry(a, b),
        simulated_input,
        result.receipts[1],
        left_convention=LEFT,
        right_convention=RIGHT,
    )


def test_a_split_adjusted_return_requires_consistent_adjustment_horizons() -> None:
    desk = MarketDesk()
    spec = market("mixed-horizon", basis="split_adjusted")
    desk.add(
        spec.series_id,
        spec,
        quote(spec, FRIDAY, "100", adjusted_through=FRIDAY + "T16:00:00Z"),
        quote(spec, MONDAY, "50", adjusted_through=MONDAY + "T16:00:00Z"),
        at=RECEIVED,
    )
    result = exercise(
        desk,
        spec,
        spec,
        rules("left", spec, "equity_price", currency="USD"),
        rules("right", spec, "equity_price", currency="USD"),
        "return",
    )
    assert (result.status, result.reason, result.result) == ("explain_only", "split_adjustment_basis_differs", ())


def test_yield_curve_spreads_use_reviewed_equal_conventions_and_exact_basis_points() -> None:
    desk = MarketDesk()
    short = market("two-year", asset="rate", unit="basis_points", tenor="2Y", metric="yield")
    long = market("ten-year", asset="rate", unit="percent", tenor="10Y", metric="yield")
    prices(desk, short, "160", "210")
    prices(desk, long, "1.90", "2.03")
    fixed = {"day_count": "actual_365", "compounding": "annual", "exposure": "synthetic-treasury-curve"}
    left = rules("left", long, "yield", tenor="10Y", **fixed)
    right = rules("right", short, "yield", tenor="2Y", **fixed)
    spread = exercise(desk, long, short, left, right, "spread")
    assert (spread.status, spread.unit, spread.result) == ("normalize", "basis_points", (Fraction(30), Fraction(-7)))
    opposite = exercise(
        desk, short, long, right.model_copy(update={"id": "left"}), left.model_copy(update={"id": "right"}), "spread"
    )
    assert opposite.result == tuple(-number for number in spread.result)
    assert exercise(desk, long, short, left, right.model_copy(update={"exposure": "foreign"}), "spread").reason == (
        "yield_curves_differ"
    )
    assert exercise(desk, long, short, left, right.model_copy(update={"day_count": "actual_360"}), "spread").reason == (
        "fixed_income_basis_differs"
    )
    copy = market("year-alias", asset="rate", unit="basis_points", tenor="24M", metric="yield")
    prices(desk, copy, "170", "195")
    equivalent = exercise(
        desk,
        short,
        copy,
        right.model_copy(update={"id": "left"}),
        rules("right", copy, "yield", tenor="24M", **fixed),
        "spread",
    )
    assert equivalent.reason == "yield_spread_requires_distinct_comparable_tenors"
