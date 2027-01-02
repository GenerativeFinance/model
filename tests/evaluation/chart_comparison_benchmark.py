"""Matched public synthetic chart questions with template and retrieval-assisted rule controls."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from statistics import median, quantiles
from time import perf_counter_ns
from typing import Any

from evaluation.chart_cases import BASE_NOTES, BPS, EUR, NOW, PCT, authority, cell, make_reference, quantity, series

from gefi_model.canonical import digest
from gefi_model.contracts.chart import ChartCell, ChartUnit, number
from gefi_model.contracts.chart_explanation import CellCitation
from gefi_model.evaluation.chart_reasoning import Conclusion, ConclusionKind, ReasoningResponse, score
from gefi_model.evaluation.chart_types import (
    Abstention,
    ChartTask,
    Note,
    Observation,
    Pair,
    Reference,
    Response,
    Result,
    Statement,
    StructuredWindow,
    UseKind,
    ViewKind,
)


@dataclass(frozen=True)
class Card:
    """An approved method reference. Cards carry conventions and constraints, without task inputs or answers."""

    operation: str
    view: ViewKind
    notes: tuple[Note, ...]


CARDS = (
    Card("rate_change_pp", "time_series", ()),
    Card("curve_inversion", "maturity_curve", ("endpoint_comparison",)),
    Card("difference", "cash_flow_projection", ()),
    Card("observation", "cash_flow_projection", ()),
    Card("expected_value", "distribution", ("discrete_probability_mass",)),
    Card("rate_sensitivity", "sensitivity", ("sampled_rate_sensitivity",)),
    Card("effective_duration", "sensitivity", ("symmetric_repricing_duration",)),
)
FAMILIES = (
    "cash-flow-change", "yield-inversion", "rate-points", "forecast-record", "forecast-from-history",
    "conditional-cash",
    "discrete-distribution", "incomplete-mass", "rate-sensitivity", "duration", "mixed-currency", "causal-question",
)  # fmt: skip


@dataclass(frozen=True)
class Case:
    family: str
    reference: Reference
    answerable: bool


def _rows(*values: tuple[str, ...]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return tuple((f"2026-01-{i:02d}", pair) for i, pair in enumerate(values, 1))


def _ordinal(values: tuple[tuple[str, ...], ...]) -> tuple[tuple[tuple[str, tuple[str, ...]], ...], dict[str, Any]]:
    rows = tuple((f"row-{i}", pair) for i, pair in enumerate(values))
    return rows, {"kind": "ordinal", "labels": tuple(label for label, _ in rows)}


def case(family: str, index: int) -> Case:
    case_id = f"{family}-{index}"
    identity = {"yield-inversion": "GF-M04", "duration": "GF-M05", "rate-sensitivity": "GF-M32",
                "rate-points": "GF-M01", "discrete-distribution": "GF-M89", "incomplete-mass": "GF-M89"}  # fmt: skip
    opts: dict[str, Any] = {"case": case_id, "identity": identity.get(family, "GF-M38")}
    first, second = 10000 + index, 9800 + index
    task: ChartTask
    if family in ("discrete-distribution", "incomplete-mass", "rate-sensitivity", "duration"):
        vals: tuple[tuple[str, ...], ...]
        distribution = family in ("discrete-distribution", "incomplete-mass")
        operation = {"rate-sensitivity": "rate_sensitivity", "duration": "effective_duration"}.get(
            family, "expected_value"
        )
        task = StructuredWindow.model_validate({"id": "answer", "operation": operation,
                                               "outcome": "outcome", "coordinate": "coordinate"})  # fmt: skip
        if distribution:
            vals = ((str(80 + index), "25"), (str(100 + index), "50"),
                    (str(140 + index), "25" if family == "discrete-distribution" else "20"))  # fmt: skip
        elif family == "duration":
            multiplier = index + 1
            vals = tuple(
                (str(price * multiplier), shock) for price, shock in ((10525, "-50"), (10000, "0"), (9575, "50"))
            )
        else:
            vals = ((str(first), "-25"), (str(second), "25"))
        rows, axis = _ordinal(vals)
        opts |= {"axis": axis, "kind": "distribution" if distribution else "sensitivity",
                 "meanings": ("price", "probability" if distribution else "rate"),
                 "columns": (series("outcome", role="actual" if distribution else "scenario",
                                    scenario=None if distribution else "repriced"),
                             series("coordinate", PCT if distribution else BPS, role="input"))}  # fmt: skip
    elif family in ("forecast-record", "forecast-from-history"):
        task = Observation(id="answer", operation="observation", cell=cell(0))
        rows = _rows((str(first),))
        opts["intent"] = "forecast"
        if family == "forecast-record":
            opts |= {"kind": "cash_flow_projection", "columns": (series(role="forecast"),)}
    elif family == "mixed-currency":
        task = Pair(id="answer", operation="difference", first=cell(0), second=cell(0, "foreign"))
        rows = _rows((str(first), str(second)))
        opts |= {"columns": (series(), series("foreign", EUR)), "meanings": ("cash", "cash")}
    else:
        operation = {"yield-inversion": "curve_inversion", "rate-points": "rate_change_pp"}.get(family, "difference")
        task = Pair.model_validate({"id": "answer", "operation": operation, "first": cell(0), "second": cell(1)})
        rows = _rows((str(first),), (str(second),))
        if family == "yield-inversion":
            rows = (("6", (str(first),)), ("24", (str(second),)))
            opts |= {"kind": "maturity_curve", "axis": {"kind": "maturity", "unit": "months"},
                     "meanings": ("yield",), "columns": (series(unit=BPS),)}  # fmt: skip
        elif family == "rate-points":
            rows = _rows((str(Decimal(index) / 100 + 2),), (str(Decimal(index) / 100 + 3),))
            opts |= {"meanings": ("rate",), "columns": (series(unit=PCT),)}
        elif family == "conditional-cash":
            opts |= {"kind": "cash_flow_projection", "columns": (series(role="scenario", scenario="downside"),),
                     "intent": "scenario"}  # fmt: skip
        elif family == "causal-question":
            opts["intent"] = "other"
    reference = make_reference((task,), rows, **opts)
    answerable = family not in ("mixed-currency", "incomplete-mass", "forecast-from-history", "causal-question")
    return Case(family, reference, answerable)


class _Reject(Exception):
    pass


def _candidate(ref: Reference, *, retrieve: bool) -> ReasoningResponse:
    """Use the table and optional method cards, with no evaluator or authority input."""
    task = ref.plan.tasks[0]
    role = ref.view.series[0].role
    card = next((entry for entry in CARDS if (entry.operation, entry.view) == (task.operation, ref.plan.kind)), None)
    notes = BASE_NOTES
    use: UseKind = "recorded"
    kind: ConclusionKind = "recorded_observation"
    try:
        if ref.question.intent == "other":
            raise _Reject("unsupported_semantics")
        if ref.question.intent == "forecast" and (role != "forecast" or not retrieve):
            raise _Reject("forecast_evidence_missing" if retrieve else "unsupported_semantics")
        if role in ("forecast", "scenario"):
            if not retrieve or card is None:
                raise _Reject("unsupported_semantics")
            if role == "forecast":
                use, kind, notes = "forecast", "recorded_forecast", ("selected_window", "recorded_forecast")
            else:
                use, kind, notes = "scenario", "conditional_outcome", ("selected_window", "conditional_scenario")
        if isinstance(task, StructuredWindow):
            if not retrieve or card is None:
                raise _Reject("unsupported_semantics")
            result, cells = _structured(ref, task)
            if task.operation == "expected_value":
                use, kind, notes = "distribution", "distribution_summary", ("selected_window",)
        elif isinstance(task, (Pair, Observation)):
            result, cells = _simple(ref, task, card if retrieve else None)
        else:
            raise _Reject("unsupported_semantics")
    except _Reject as error:
        item = Abstention.model_validate({"status": "abstained", "id": task.id, "reason": str(error)})
        return ReasoningResponse(chart=Response(plan_digest=digest(ref.plan.to_wire()), items=(item,)), conclusions=())
    role_by_name = {item.id: item.role for item in ref.view.series}
    meaning_by_name = {item.series: item.kind for item in ref.plan.series}
    roles = tuple(dict.fromkeys(role_by_name[held.series] for held in cells))
    kinds = tuple(dict.fromkeys(meaning_by_name[held.series] for held in cells))
    refs = {item.key(): evidence.id for evidence in ref.evidence.records for item in evidence.cells}
    cited = tuple(CellCitation(cell=held, evidence_id=refs[held.key()]) for held in cells if held.key() in refs)
    statement = Statement.model_validate({"status": "answered", "id": task.id, "result": result,
        "meaning": {"view": ref.plan.kind, "operation": task.operation, "use": use, "roles": roles, "kinds": kinds},
        "evidence": cited, "uncertainty": (*notes, *(card.notes if retrieve and card else ())),
    })  # fmt: skip
    return ReasoningResponse(chart=Response(plan_digest=digest(ref.plan.to_wire()), items=(statement,)),
                             conclusions=(Conclusion(task=task.id, kind=kind, confidence="asserted"),))  # fmt: skip


def _simple(ref: Reference, task: Pair | Observation, card: Card | None) -> tuple[Result, tuple[ChartCell, ...]]:
    def read(selection: ChartCell) -> tuple[str, ChartUnit]:
        index, column = next((i, item) for i, item in enumerate(ref.view.series) if item.id == selection.series)
        text = ref.view.rows[selection.row - ref.view.row_range.start].values[index]
        if text is None:
            raise _Reject("missing_observation")
        if column.unit is None:
            raise _Reject("unknown_unit")
        return text, column.unit

    if isinstance(task, Observation):
        exact, unit = read(task.cell)
        return Result(quantity=quantity(exact, unit)), (task.cell,)
    left, unit = read(task.first)
    right, right_unit = read(task.second)
    if unit != right_unit:
        raise _Reject("incompatible_units")
    a, b = number(left), number(right)
    if task.operation == "difference":
        result = Result(quantity=quantity(str(a - b), unit))
    elif card and task.operation == "curve_inversion":
        result = Result(relation="inverted" if a > b else "not_inverted")
    elif card and task.operation == "rate_change_pp":
        result = Result(
            quantity=quantity(str(b - a), ChartUnit(code="percentage_points", currency=None, minor_digits=None))
        )
    else:
        raise _Reject("unsupported_semantics")
    return result, (task.first, task.second)


def _structured(ref: Reference, task: StructuredWindow) -> tuple[Result, tuple[ChartCell, ...]]:
    values = tuple(
        (Fraction(left), Fraction(right))
        for row in ref.view.rows
        for left, right in [row.values]
        if left is not None and right is not None
    )
    if len(values) != len(ref.view.rows):
        raise _Reject("missing_observation")
    held = ref.view.series[0].unit
    assert held is not None
    places = tuple(cell(i, name) for name in (task.outcome, task.coordinate) for i in range(len(values)))
    if task.operation == "expected_value":
        if sum(weight for _, weight in values) != 100 or min(weight for _, weight in values) < 0:
            raise _Reject("invalid_probability_mass")
        result = sum(outcome * weight for outcome, weight in values) / 100
        return Result(quantity=quantity(str(result), held)), places
    if task.operation == "rate_sensitivity":
        (start, low), (end, high) = values
        return Result(quantity=quantity(str((end - start) / ((high - low) / 100)), held),
                      per="percentage_points"), places  # fmt: skip
    (down, lower), (base, _), (up, upper) = values
    estimate = -(up - down) / base / ((upper - lower) / 10_000)
    return Result(quantity=quantity(str(estimate), ChartUnit(code="years", currency=None, minor_digits=None))), places


def measure(repeats: int = 100) -> dict[str, Any]:
    population = tuple(case(family, i) for family in FAMILIES for i in range(repeats))
    if not population:
        raise ValueError("a matched comparison requires at least one case per family")
    arms = {}
    for name in ("template", "retrieval_assisted_rules"):
        results: Counter[str] = Counter()
        by_family: dict[str, Counter[str]] = {}
        dimensions: dict[str, Counter[str]] = {}
        timings = []
        for held in population:
            started = perf_counter_ns()
            candidate = _candidate(held.reference, retrieve=name == "retrieval_assisted_rules")
            scored = score(held.reference, authority(held.reference), candidate, now=NOW)
            timings.append((perf_counter_ns() - started) / 1e6)
            assert scored["chart"]["answerable"] == int(held.answerable)
            counts = {
                "questions": 1,
                "answerable": int(held.answerable),
                "accepted": scored["accepted_answers"],
                "correct_abstentions": scored["chart"]["correct_abstentions"],
                "false_confidence": scored["false_confidence"],
                "unsupported": scored["unsupported_answers"],
                "unjustified_or_mismatched_refusals": scored["chart"]["dimensions"]["abstention"].get("failed", 0),
            }
            results.update(counts)
            by_family.setdefault(held.family, Counter()).update(counts)
            for name_of_check, outcomes in scored["chart"]["dimensions"].items():
                dimensions.setdefault(name_of_check, Counter()).update(outcomes)
            dimensions.setdefault("conclusion", Counter()).update(scored["conclusion_counts"])
        arms[name] = {
            "totals": results,
            "by_family": by_family,
            "dimensions": dimensions,
            "p50_ms": round(median(timings), 3),
            "p95_ms": round(quantiles(timings, n=20, method="inclusive")[18], 3),
        }
    return {
        "format": "gefi.model.matched-chart-comparison.v1",
        "integration": "mock",
        "qualifies": "nothing",
        "cases": len(population),
        "population_digest": digest([held.reference.plan.to_wire() for held in population]),
        "arms": arms
        | {"approved_model": {"status": "not_run", "reason": "approved_model_and_independent_protocol_unavailable"}},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=100)
    args = parser.parse_args()
    print(json.dumps(measure(args.repeats), indent=2, sort_keys=True))
