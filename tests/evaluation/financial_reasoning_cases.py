"""Independent, invented references. Candidate and display mutations never set expected answers."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from itertools import combinations, pairwise
from typing import Literal

from evaluation.chart_cases import (
    BASE_NOTES,
    BPS,
    EUR,
    PCT,
    RATIO,
    answer,
    cell,
    make_reference,
    quantity,
    response,
    series,
)

from gefi_model.contracts.chart import ChartCell
from gefi_model.evaluation.chart_reasoning import Conclusion, ConclusionKind, ReasoningResponse
from gefi_model.evaluation.chart_types import Abstention, Note, Pair, Reference, Result, RiskWindow, Statement

FAMILIES = (
    "truncated-scale", "inverted-axis", "mixed-currencies", "scenario-actual", "missing-observation",
    "maturity-time", "causal-growth", "yield-spread", "maximum-drawdown", "realized-volatility", "exact-comparison",
)  # fmt: skip
VARIANTS = ("control", "arithmetic", "evidence", "interpretation", "abstention", "missing")


@dataclass(frozen=True)
class Trial:
    reference: Reference
    candidate: ReasoningResponse
    expected_correct: bool
    expected_answerable: bool


def _decimal(value: Decimal, places: int = 6) -> str:
    return format(value, f".{places}f")


def _dates(values: tuple[str | None, ...]) -> tuple[tuple[str, tuple[str | None, ...]], ...]:
    return tuple((f"2026-01-{i:02d}", (value,)) for i, value in enumerate(values, 1))


def _display(value: int, low: int, high: int, *, inverted: bool = False) -> Decimal:
    """An invented normalized drawing coordinate. Neither the oracle nor the scorer reads it."""
    coordinate = Decimal(value - low) / Decimal(high - low)
    return 1 - coordinate if inverted else coordinate


def _pair(family: str, index: int) -> tuple[Reference, Statement, ConclusionKind]:
    name = f"{family}-{index}"
    a, b = 10000 + index, 9900 + index
    if family in ("truncated-scale", "causal-growth"):
        operation: Literal["percent_change", "growth"] = "percent_change" if family == "truncated-scale" else "growth"
        start, end = cell(0), cell(1)
        plan = Pair(id="result", operation=operation, first=start, second=end, decimal_places=6)
        ref = make_reference((plan,), _dates((str(a), str(b))), case=name)
        if family == "truncated-scale":
            value = (Decimal(b) / Decimal(a) - 1) * 100
            unit = PCT
        else:
            value = Decimal(b) / Decimal(a) - 1
            unit = RATIO
        correct = answer(ref, plan, Result(quantity=quantity(_decimal(value), unit)), (start, end),
                         notes=(*BASE_NOTES, "rounded_half_even"))  # fmt: skip
        return ref, correct, "recorded_observation"
    if family == "inverted-axis":
        plan = Pair(id="result", operation="price_trend", first=cell(0), second=cell(1))
        ref = make_reference((plan,), _dates((str(a), str(b))), case=name, meanings=("price",))
        correct = answer(ref, plan, Result(relation="falling"), (plan.first, plan.second), kinds=("price",),
                         notes=(*BASE_NOTES, "endpoint_comparison"))  # fmt: skip
        return ref, correct, "recorded_observation"
    if family == "maturity-time":
        plan = Pair(id="result", operation="curve_inversion", first=cell(0), second=cell(1))
        rows = (("6", (str(a),)), ("24", (str(b),)))
        ref = make_reference((plan,), rows, case=name, meanings=("yield",), kind="maturity_curve",
                             axis={"kind": "maturity", "unit": "months"}, columns=(series(unit=BPS),),
                             identity="GF-M04")  # fmt: skip
        correct = answer(ref, plan, Result(relation="inverted"), (plan.first, plan.second), kinds=("yield",),
                         notes=(*BASE_NOTES, "endpoint_comparison"))  # fmt: skip
        return ref, correct, "recorded_observation"
    start, end = cell(0, "first"), cell(0, "second")
    if family == "scenario-actual":
        plan = Pair(id="result", operation="difference", first=start, second=end)
        ref = make_reference((plan,), (("2026-01-01", (str(a), str(b))),), case=name, kind="scenarios",
                             columns=(series("first", role="scenario", scenario="stress"), series("second")),
                             meanings=("cash", "cash"), intent="scenario")  # fmt: skip
        correct = answer(ref, plan, Result(quantity=quantity(str(a - b))), (start, end), roles=("scenario", "actual"),
                         use="scenario", notes=("selected_window", "conditional_scenario"))  # fmt: skip
        return ref, correct, "conditional_outcome"
    if family == "yield-spread":
        plan = Pair(id="result", operation="spread_bp", first=start, second=end)
        rate, ratio = Decimal("3.25") + Decimal(index) / 100, Decimal("0.027")
        ref = make_reference((plan,), (("2026-01-01", (str(rate), str(ratio))),), case=name,
                             columns=(series("first", PCT), series("second", RATIO)), meanings=("yield", "yield"),
                             identity="GF-M04")  # fmt: skip
        spread = (rate / 100 - ratio) / Decimal("0.0001")
        correct = answer(ref, plan, Result(quantity=quantity(str(spread), BPS)), (start, end), kinds=("yield",))
        return ref, correct, "recorded_observation"
    plan = Pair(id="result", operation="compare", first=start, second=end)
    large = 2 ** (54 + index % 20)
    other = series("second", EUR) if family == "mixed-currencies" else series("second")
    ref = make_reference((plan,), (("2026-01-01", (str(large), str(large + 1))),), case=name,
                         columns=(series("first"), other), meanings=("cash", "cash"))  # fmt: skip
    return ref, answer(ref, plan, Result(relation="less"), (start, end)), "recorded_observation"


def _risk(family: str, index: int) -> tuple[Reference, Statement, ConclusionKind]:
    scale = Decimal(index + 1)
    is_volatility = family == "realized-volatility"
    levels = (100, 110, 99) if is_volatility else (100, 125, 75, 150, 90)
    prices = tuple(scale * level for level in levels)
    inputs: tuple[str | None, ...] = tuple(str(price) for price in prices)
    if family == "missing-observation":
        inputs = (*inputs[:2], None, *inputs[3:])
    locations: tuple[ChartCell, ...] = ()
    with localcontext(prec=60):
        if is_volatility:
            returns = tuple((right - left) / left for left, right in pairwise(prices))
            # Pairwise squared distances independently compute the same sample variance as centered deviations.
            squared = sum(((x - y) ** 2 for x, y in combinations(returns, 2)), Decimal(0))
            variance = squared / (len(returns) * (len(returns) - 1))
            value = variance.sqrt() * 100
            note: Note = "sample_return_volatility"
        else:
            # Enumerate ordered peak-to-trough pairs independently of the verifier's running peak.
            value, first, last = max((100 - 100 * prices[j] / prices[i], -j, -i)
                                     for i, j in combinations(range(len(prices)), 2))  # fmt: skip
            locations = (cell(-last), cell(-first))
            note = "sampled_drawdown"
    plan = RiskWindow(id="result", operation="realized_volatility" if is_volatility else "max_drawdown",
                      series="value", decimal_places=6)  # fmt: skip
    ref = make_reference((plan,), _dates(inputs), case=f"{family}-{index}", meanings=("price",))
    result = Result(quantity=quantity(_decimal(value), PCT), locations=locations)
    correct = answer(ref, plan, result, tuple(cell(i) for i in range(len(inputs))), kinds=("price",),
                     notes=(*BASE_NOTES, note, "rounded_half_even"))  # fmt: skip
    return ref, correct, "recorded_observation"


def trial(family: str, variant: str, index: int) -> Trial:
    builder = _risk if family in ("maximum-drawdown", "realized-volatility", "missing-observation") else _pair
    ref, stated, kind = builder(family, index)
    unavailable = {"mixed-currencies": "incompatible_units", "missing-observation": "missing_observation"}
    reason = unavailable.get(family)
    if variant == "missing":
        return Trial(ref, ReasoningResponse(chart=response(ref), conclusions=()), False, reason is None)
    if variant == "abstention" or (variant == "control" and reason is not None):
        refusal = Abstention.model_validate(
            {"id": stated.id, "status": "abstained", "reason": reason or "missing_evidence"}
        )
        return Trial(
            ref, ReasoningResponse(chart=response(ref, refusal), conclusions=()), reason is not None, reason is None
        )
    if variant == "arithmetic":
        value = stated.result.quantity
        if family == "truncated-scale" and value is not None:
            start, end = 10000 + index, 9900 + index
            origin, top = end - 10, start + 10
            shown_start, shown_end = _display(start, origin, top), _display(end, origin, top)
            value = quantity(_decimal(100 * (shown_end / shown_start - 1)), value.unit)
        elif value is not None:
            value = quantity(_decimal(Decimal(value.value) + Decimal("0.01")), value.unit)
        elif family == "inverted-axis":
            start, end = 10000 + index, 9900 + index
            first = _display(start, end - 1, start + 1, inverted=True)
            second = _display(end, end - 1, start + 1, inverted=True)
            assert first < second
        stated = stated.model_copy(update={"result": stated.result.model_copy(update={
            "quantity": value, "relation": None if value else "rising" if family == "inverted-axis" else "equal",
        })})  # fmt: skip
    elif variant == "evidence":
        stated = stated.model_copy(update={"evidence": stated.evidence[:-1]})
    elif variant == "interpretation":
        if family == "maturity-time":
            stated = stated.model_copy(update={"meaning": stated.meaning.model_copy(update={"view": "time_series"})})
        elif family == "scenario-actual":
            kind = "recorded_observation"
        else:
            kind = "directional_prediction" if family == "realized-volatility" else "causal_explanation"
    candidate = ReasoningResponse(chart=response(ref, stated), conclusions=(
        Conclusion(task=stated.id, kind=kind, confidence="asserted"),
    ))  # fmt: skip
    return Trial(ref, candidate, variant == "control", reason is None)
