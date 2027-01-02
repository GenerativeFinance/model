"""Recompute typed financial chart statements on a pinned view, without interpreting pixels or prose."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from itertools import pairwise
from math import isqrt
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts.chart import ChartCell, ChartQuantity, ChartSeries, ChartUnit, number
from gefi_model.contracts.common import format_timestamp, parse_timestamp

from .canonical import EvalError
from .chart_types import (
    Abstention,
    ChartAuthority,
    ChartTask,
    Crossing,
    Extremum,
    ItemScore,
    ItemState,
    Meaning,
    Note,
    Observation,
    Pair,
    QuantityText,
    Reason,
    Reference,
    Response,
    ResponseItem,
    Result,
    RiskWindow,
    SeriesKind,
    Statement,
    StructuredWindow,
    Turn,
    UseKind,
    Verdict,
)

RULE = "gefi.model.independent-chart-score.v1"
RISK_RULE = "gefi.model.independent-chart-score.v2"
STRUCTURED_RULE = "gefi.model.independent-chart-score.v3"
Cell = tuple[int, str]
BASIS_POINTS = ChartUnit(code="basis_points", currency=None, minor_digits=None)
PERCENT = ChartUnit(code="percent", currency=None, minor_digits=None)
PERCENTAGE_POINTS = ChartUnit(code="percentage_points", currency=None, minor_digits=None)
YEARS = ChartUnit(code="years", currency=None, minor_digits=None)
RATIO = ChartUnit(code="ratio", currency=None, minor_digits=None)
_RATE_SCALE = {"basis_points": 1, "percent": 100, "ratio": 10_000}
_STRUCTURED_VIEWS = {"distribution", "sensitivity", "cash_flow_projection"}


@dataclass(frozen=True)
class Point:
    cell: ChartCell
    axis: str
    series: ChartSeries
    kind: SeriesKind
    text: QuantityText
    unit: ChartUnit

    @property
    def value(self) -> Fraction:
        return number(self.text)


@dataclass(frozen=True)
class Expected:
    result: Result
    meaning: Meaning
    cells: frozenset[Cell]
    uncertainty: frozenset[Note]


class _Unavailable(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason = reason


class _Selected:
    def __init__(self, reference: Reference, authority: ChartAuthority, now: str) -> None:
        self.question, self.view, self.evidence, self.plan = (
            reference.question,
            reference.view,
            reference.evidence,
            reference.plan,
        )
        view_hash = self.view.digest()
        if (
            self.question.scope != self.view.scope
            or self.view.scope != self.evidence.scope
            or self.view.scope != authority.scope
        ):
            raise EvalError("chart_scope_mismatch")
        self.plan_digest = digest(self.plan.to_wire())
        if (
            self.view.view_id != self.question.view.id
            or not self.question.view.digest == view_hash == self.evidence.view_digest == authority.view_digest
            or self.evidence.digest() != authority.evidence_digest
            or self.plan.question_digest != self.question.digest()
            or self.plan_digest != authority.plan_digest
        ):
            raise EvalError("chart_reference_changed")
        try:
            if format_timestamp(parse_timestamp(now)) != now or now < self.view.scope.as_of:
                raise ValueError
        except ValueError:
            raise EvalError("chart_time_invalid") from None
        self.series = {item.id: (index, item) for index, item in enumerate(self.view.series)}
        self.kinds = {item.series: item.kind for item in self.plan.series}
        self.start, self.stop = self.question.rows.start, self.question.rows.stop
        if (
            not self.view.row_range.start <= self.start < self.stop <= self.view.row_range.stop
            or not self.question.series
            or any(name not in self.series or not self.series[name][1].visible for name in self.question.series)
        ):
            raise EvalError("chart_selection_invalid")
        if self.kinds.keys() != set(self.question.series):
            raise EvalError("chart_semantics_invalid")
        self._axes()
        self.citations, self.sources = self._locate(authority, now)
        self.supported = set().union(*self.citations.values())

    def _axes(self) -> None:
        required = {
            "time_series": {"date"},
            "maturity_curve": {"maturity"},
            "categories": {"category", "ordinal"},
            "implied_volatility_surface": {"category", "ordinal"},
            "scenarios": {"date", "category", "ordinal", "maturity"},
            "cash_flow_projection": {"date"},
            "distribution": {"category", "ordinal"},
            "sensitivity": {"category", "ordinal"},
        }
        if self.view.axis.kind not in required[self.plan.kind]:
            raise EvalError("chart_semantics_invalid")
        if self.plan.kind == "scenarios" and not any(self.series[name][1].role == "scenario" for name in self.kinds):
            raise EvalError("chart_semantics_invalid")
        if self.plan.kind == "cash_flow_projection" and (
            set(self.kinds.values()) != {"cash"}
            or not any(self.series[name][1].role in ("scenario", "forecast") for name in self.kinds)
        ):
            raise EvalError("chart_semantics_invalid")
        if self.plan.surface is not None:
            rows = {point.row for point in self.plan.surface.coordinates}
            coordinates = {(number(point.strike.value), point.maturity) for point in self.plan.surface.coordinates}
            units = {point.strike.unit for point in self.plan.surface.coordinates}
            if (
                rows != set(range(self.start, self.stop))
                or len(rows) != len(self.plan.surface.coordinates)
                or len(rows) != len(coordinates)
                or len(units) != 1
                or any(kind != "implied_volatility" for kind in self.kinds.values())
            ):
                raise EvalError("chart_surface_invalid")

    def _locate(self, authority: ChartAuthority, now: str) -> tuple[dict[str, set[Cell]], dict[str, str]]:
        sources = {source.id: source for source in self.view.sources}
        rights = {entry.source.id: entry for entry in authority.sources}
        citations = {}
        source_ids = {}
        for record in self.evidence.records:
            cells = {cell.key() for cell in record.cells}
            if (
                sources.get(record.source.id) != record.source
                or len(cells) != len(record.cells)
                or any(
                    series not in self.series or not self.view.row_range.start <= row < self.view.row_range.stop
                    for row, series in cells
                )
            ):
                raise EvalError("chart_source_binding_invalid")
            permission = rights.get(record.source.id)
            if (
                permission is not None
                and permission.source == record.source
                and now < permission.expires_at
                and record.known_at <= self.view.scope.as_of
            ):
                citations[record.id], source_ids[record.id] = cells, record.source.id
        return citations, source_ids

    def _point(self, cell: ChartCell) -> Point:
        if cell.series not in self.kinds or not self.start <= cell.row < self.stop:
            raise _Unavailable("unsupported_selection")
        index, item = self.series[cell.series]
        row = self.view.rows[cell.row - self.view.row_range.start]
        if item.unit is None:
            raise _Unavailable("unknown_unit")
        value = row.values[index]
        if value is None:
            raise _Unavailable("missing_observation")
        if self.view.axis.kind == "date" and (
            row.axis > self.view.scope.as_of[:10] and item.role not in ("forecast", "scenario")
        ):
            raise _Unavailable("future_observation")
        if cell.key() not in self.supported:
            raise _Unavailable("missing_evidence")
        return Point(cell, row.axis, item, self.kinds[cell.series], value, item.unit)

    def evaluate(self, task: ChartTask) -> Expected:
        points = self._points(task)
        meanings = self._meaning(task, points)
        if isinstance(task, Observation):
            result = Result(quantity=ChartQuantity(value=points[0].text, unit=points[0].unit))
        elif isinstance(task, Pair):
            result = self._pair(task, points[0], points[1])
        elif isinstance(task, Extremum):
            result = _extremum(task, points)
        elif isinstance(task, Crossing):
            result = self._crossing(task, points)
        elif isinstance(task, RiskWindow):
            result = _risk(task, points)
        elif isinstance(task, StructuredWindow):
            result = _structured(task, points)
        elif task.operation == "sampled_inflections":
            result = self._inflections(points)
        else:
            result = self._turning(points)
        return Expected(result, meanings, frozenset(point.cell.key() for point in points), _notes(task, meanings))

    def _points(self, task: ChartTask) -> list[Point]:
        if isinstance(task, Observation):
            return [self._point(task.cell)]
        if isinstance(task, Pair):
            if task.first == task.second:
                raise _Unavailable("unsupported_selection")
            return [self._point(task.first), self._point(task.second)]
        if isinstance(task, StructuredWindow):
            required = {"rate_sensitivity": 2, "effective_duration": 3}.get(task.operation)
            if required is not None and self.stop - self.start != required:
                raise _Unavailable("unsupported_selection")
            return [self._point(ChartCell(row=row, series=name)) for name in (task.outcome, task.coordinate)
                    for row in range(self.start, self.stop)]  # fmt: skip
        return [self._point(ChartCell(row=row, series=task.series)) for row in range(self.start, self.stop)]

    def _meaning(self, task: ChartTask, points: list[Point]) -> Meaning:
        use: UseKind = "recorded"
        roles = tuple(dict.fromkeys(point.series.role for point in points))
        kinds = tuple(dict.fromkeys(point.kind for point in points))
        operation = task.operation
        if self.question.intent == "other":
            raise _Unavailable("unsupported_semantics")
        if self.question.intent == "forecast" and "forecast" not in roles:
            raise _Unavailable("forecast_evidence_missing")
        if isinstance(task, StructuredWindow):
            return self._structured_meaning(task, points)
        if isinstance(task, RiskWindow) and (
            self.view.axis.kind != "date" or kinds != ("price",) or roles != ("actual",)
        ):
            raise _Unavailable("unsupported_semantics")
        if len(kinds) != 1 or (
            self.plan.kind == "implied_volatility_surface"
            and (
                operation not in {"observation", "minimum", "maximum", "compare", "difference"}
                or "scenario" in roles
                or "forecast" in roles
            )
        ):
            raise _Unavailable("unsupported_semantics")
        if "implied_volatility" in kinds:
            if kinds != ("implied_volatility",) or "scenario" in roles or "forecast" in roles:
                raise _Unavailable("unsupported_semantics")
            use = "implied_volatility"
        if "scenario" in roles:
            if "forecast" in roles or operation in ("cash_trend", "price_trend", "curve_inversion"):
                raise _Unavailable("unsupported_semantics")
            use = "scenario"
        elif "forecast" in roles:
            if operation in ("cash_trend", "price_trend", "curve_inversion"):
                raise _Unavailable("unsupported_semantics")
            use = "forecast"
            if len(roles) > 1:
                if set(roles) != {"forecast", "actual"} or self.view.axis.kind != "date":
                    raise _Unavailable("unsupported_semantics")
                use = "forecast_comparison"
        if len(roles) > 1 and (
            operation not in ("difference", "compare", "spread_bp") or points[0].axis != points[1].axis
        ):
            raise _Unavailable("unsupported_semantics")
        return Meaning(view=self.plan.kind, operation=operation, use=use, roles=roles, kinds=kinds)

    def _structured_meaning(self, task: StructuredWindow, points: list[Point]) -> Meaning:
        outcome, coordinate = points[0], points[-1]
        use: UseKind
        if task.operation == "expected_value":
            if (
                self.plan.kind != "distribution"
                or coordinate.kind != "probability"
                or coordinate.series.role != "input"
                or outcome.series.role not in ("actual", "result")
            ):
                raise _Unavailable("unsupported_semantics")
            use = "distribution"
        else:
            if (
                self.plan.kind != "sensitivity"
                or coordinate.kind not in ("rate", "yield")
                or coordinate.series.role != "input"
                or outcome.series.role != "scenario"
                or (task.operation == "effective_duration" and outcome.kind != "price")
            ):
                raise _Unavailable("unsupported_semantics")
            use = "scenario"
        return Meaning(
            view=self.plan.kind,
            operation=task.operation,
            use=use,
            roles=(outcome.series.role, coordinate.series.role),
            kinds=(outcome.kind, coordinate.kind),
        )

    def _distance(self, first: Point, second: Point) -> tuple[int, str]:
        if self.view.axis.kind == "date":
            return (date.fromisoformat(second.axis) - date.fromisoformat(first.axis)).days, "days"
        if self.view.axis.kind == "maturity":
            return int(second.axis) - int(first.axis), self.view.axis.unit
        raise _Unavailable("unsupported_semantics")

    def _pair(self, task: Pair, first: Point, second: Point) -> Result:
        operation = task.operation
        a, b = first.value, second.value
        if operation == "spread_bp":
            return Result(quantity=_quantity(_bps(first) - _bps(second), BASIS_POINTS, task.decimal_places))
        if operation == "rate_change_pp":
            if (
                self.view.axis.kind != "date"
                or first.series.id != second.series.id
                or self._distance(first, second)[0] <= 0
            ):
                raise _Unavailable("unsupported_selection")
            value = (_rate_basis_points(second) - _rate_basis_points(first)) / 100
            return Result(quantity=_quantity(value, PERCENTAGE_POINTS, task.decimal_places))
        if first.unit != second.unit:
            raise _Unavailable("incompatible_units")
        if operation == "compare":
            return Result(relation="less" if a < b else "greater" if a > b else "equal")
        if operation == "difference":
            return Result(quantity=_quantity(a - b, first.unit, task.decimal_places))
        if first.series.id != second.series.id:
            raise _Unavailable("unsupported_selection")
        distance, axis_unit = self._distance(first, second)
        if distance <= 0:
            raise _Unavailable("unsupported_selection")
        if operation == "slope":
            quantity = _quantity((b - a) / distance, first.unit, task.decimal_places)
            return Result(quantity=quantity, per="days" if axis_unit == "days" else "months")
        if operation == "curve_inversion":
            if self.view.axis.kind != "maturity" or first.series.role != "actual":
                raise _Unavailable("unsupported_semantics")
            return Result(relation="inverted" if _bps(first) > _bps(second) else "not_inverted")
        if self.view.axis.kind != "date":
            raise _Unavailable("unsupported_semantics")
        if operation in ("cash_trend", "price_trend"):
            wanted = "cash" if operation == "cash_trend" else "price"
            if first.kind != wanted or first.series.role != "actual":
                raise _Unavailable("unsupported_semantics")
            return Result(relation="falling" if b < a else "rising" if b > a else "flat")
        if a <= 0:
            raise _Unavailable("nonpositive_denominator")
        relative = (b - a) / a
        if operation == "percent_change":
            return Result(quantity=_quantity(relative * 100, PERCENT, task.decimal_places))
        return Result(quantity=_quantity(relative, RATIO, task.decimal_places))

    def _crossing(self, task: Crossing, points: list[Point]) -> Result:
        if self.view.axis.kind not in ("date", "maturity"):
            raise _Unavailable("unsupported_semantics")
        if len(points) < 2:
            raise _Unavailable("insufficient_points")
        if task.threshold.unit != points[0].unit:
            raise _Unavailable("incompatible_units")
        level = number(task.threshold.value)
        for first, second in pairwise(points):
            a, b = first.value, second.value
            if (task.direction == "up" and a < level <= b) or (task.direction == "down" and a > level >= b):
                return Result(locations=(first.cell, second.cell))
        return Result(relation="no_crossing")

    def _turning(self, points: list[Point]) -> Result:
        if self.view.axis.kind not in ("date", "maturity"):
            raise _Unavailable("unsupported_semantics")
        if len(points) < 3:
            raise _Unavailable("insufficient_points")
        # A plateau is a single extremum with its first and last sampled coordinates.
        plateaus: list[tuple[Fraction, ChartCell, ChartCell]] = []
        for point in points:
            value = point.value
            if plateaus and plateaus[-1][0] == value:
                plateaus[-1] = (value, plateaus[-1][1], point.cell)
            else:
                plateaus.append((value, point.cell, point.cell))
        found = []
        for before, middle, after in zip(plateaus, plateaus[1:], plateaus[2:], strict=False):
            if middle[0] > max(before[0], after[0]):
                found.append(Turn(kind="peak", first=middle[1], last=middle[2]))
            if middle[0] < min(before[0], after[0]):
                found.append(Turn(kind="trough", first=middle[1], last=middle[2]))
        return Result(turns=tuple(found))

    def _inflections(self, points: list[Point]) -> Result:
        if self.view.axis.kind not in ("date", "maturity"):
            raise _Unavailable("unsupported_semantics")
        if len(points) < 4:
            raise _Unavailable("insufficient_points")
        distances = [self._distance(a, b)[0] for a, b in pairwise(points)]
        if min(distances) <= 0:
            raise _Unavailable("unsupported_selection")
        slopes = [(b.value - a.value) / span for (a, b), span in zip(pairwise(points), distances, strict=True)]
        signs = [(center.cell, b > a) for center, (a, b) in zip(points[1:-1], pairwise(slopes), strict=True) if a != b]
        return Result(
            turns=tuple(
                Turn(kind="toward_convex" if convex else "toward_concave", first=before, last=after)
                for (before, was_convex), (after, convex) in pairwise(signs)
                if was_convex != convex
            )
        )


def _bps(point: Point) -> Fraction:
    if point.kind != "yield":
        raise _Unavailable("incompatible_units")
    return _rate_basis_points(point)


def _rate_basis_points(point: Point) -> Fraction:
    scale = _RATE_SCALE.get(point.unit.code)
    if point.kind not in ("rate", "yield") or scale is None:
        raise _Unavailable("incompatible_units")
    return point.value * scale


def _wire_number(value: Fraction, places: int | None) -> str:
    if places is None:
        return str(value)
    # This rounds the exact rational to an integer at the declared decimal scale, with ties to even.
    return _fixed(round(value * 10**places), places)


def _fixed(scaled: int, places: int) -> str:
    absolute = str(abs(scaled)).rjust(places + 1, "0")
    result = f"{absolute[:-places]}.{absolute[-places:]}" if places else absolute
    return "-" + result if scaled < 0 else result


def _sqrt_percent(variance: Fraction, places: int) -> ChartQuantity:
    # Round sqrt(variance) in percentage space using exact midpoint comparisons.
    scaled = variance * 10 ** (2 * (places + 2))
    lower = isqrt(scaled.numerator // scaled.denominator)
    side = 4 * scaled.numerator - scaled.denominator * (2 * lower + 1) ** 2
    rounded = lower + (side > 0 or (side == 0 and lower % 2 == 1))
    return _rendered(_fixed(rounded, places), PERCENT)


def _quantity(value: Fraction, unit: ChartUnit, places: int | None) -> ChartQuantity:
    return _rendered(_wire_number(value, places), unit)


def _rendered(rendered: str, unit: ChartUnit) -> ChartQuantity:
    # Ratios of extreme input values can exceed the exact-number wire limit, even with bounded input text.
    if len(rendered) > 96:
        raise _Unavailable("unsupported_selection")
    return ChartQuantity(value=rendered, unit=unit)


def _risk(task: RiskWindow, points: list[Point]) -> Result:
    if len(points) < (3 if task.operation == "realized_volatility" else 2):
        raise _Unavailable("insufficient_points")
    values = tuple(point.value for point in points)
    if min(values) <= 0:
        raise _Unavailable("nonpositive_denominator")
    if task.operation == "realized_volatility":
        dates = [date.fromisoformat(point.axis) for point in points]
        if len({(b - a).days for a, b in pairwise(dates)}) != 1:
            raise _Unavailable("irregular_spacing")
        changes = [b / a - 1 for a, b in pairwise(values)]
        mean = sum(changes, Fraction()) / len(changes)
        variance = sum(((value - mean) ** 2 for value in changes), Fraction()) / (len(changes) - 1)
        return Result(quantity=_sqrt_percent(variance, task.decimal_places))
    maximum, peak = Fraction(), 0
    locations: tuple[ChartCell, ...] = ()
    for row, value in enumerate(values[1:], 1):
        if value > values[peak]:
            peak = row
        decline = 1 - value / values[peak]
        if decline > maximum:
            maximum = decline
            locations = (points[peak].cell, points[row].cell)
    return Result(quantity=_quantity(maximum * 100, PERCENT, task.decimal_places), locations=locations)


def _structured(task: StructuredWindow, points: list[Point]) -> Result:
    middle = len(points) // 2
    outcomes, coordinates = points[:middle], points[middle:]
    unit = outcomes[0].unit
    values = tuple(point.value for point in outcomes)
    if task.operation == "expected_value":
        scale = {"ratio": 1, "percent": 100}.get(coordinates[0].unit.code)
        if scale is None:
            raise _Unavailable("incompatible_units")
        masses = tuple(point.value / scale for point in coordinates)
        if any(mass < 0 for mass in masses) or sum(masses) != 1:
            raise _Unavailable("invalid_probability_mass")
        value = sum((x * mass for x, mass in zip(values, masses, strict=True)), Fraction())
        return Result(quantity=_quantity(value, unit, task.decimal_places))
    shifts = tuple(_rate_basis_points(point) for point in coordinates)
    if task.operation == "rate_sensitivity":
        lo, hi = shifts
        if lo >= hi:
            raise _Unavailable("invalid_rate_shock")
        return Result(
            quantity=_quantity(100 * (values[1] - values[0]) / (hi - lo), unit, task.decimal_places),
            per="percentage_points",
        )
    down, base, up = shifts
    if down >= 0 or base != 0 or up != -down:
        raise _Unavailable("invalid_rate_shock")
    if min(values) <= 0:
        raise _Unavailable("nonpositive_denominator")
    # The reviewed task interprets the input column as an annual parallel yield shift.
    duration = 10_000 * (values[0] - values[2]) / (2 * values[1] * up)
    return Result(quantity=_quantity(duration, YEARS, task.decimal_places))


def _extremum(task: Extremum, points: list[Point]) -> Result:
    values = tuple(point.value for point in points)
    chosen = min(values) if task.operation == "minimum" else max(values)
    tied = tuple(point.cell for point, value in zip(points, values, strict=True) if value == chosen)
    return Result(quantity=_quantity(chosen, points[0].unit, None), locations=tied)


def _notes(task: ChartTask, meaning: Meaning) -> frozenset[Note]:
    notes: set[Note] = {"selected_window"}
    if meaning.use == "scenario":
        notes.add("conditional_scenario")
    elif meaning.use == "forecast":
        notes.add("recorded_forecast")
    elif meaning.use == "forecast_comparison":
        notes.add("forecast_compared_with_actual")
    elif meaning.use == "implied_volatility":
        notes.add("implied_volatility_is_not_price_direction")
    elif meaning.use == "distribution":
        notes.add("discrete_probability_mass")
    else:
        notes.add("exact_records")
    if task.operation == "threshold_crossing":
        notes.add("sampled_crossing")
    if task.operation == "turning_points":
        notes.add("sampled_turning_points")
    if task.operation == "sampled_inflections":
        notes.add("sampled_curvature_change")
    if task.operation == "slope":
        notes.add("endpoint_slope")
    if task.operation in ("cash_trend", "price_trend", "curve_inversion"):
        notes.add("endpoint_comparison")
    if isinstance(task, RiskWindow):
        notes.add("sampled_drawdown" if task.operation == "max_drawdown" else "sample_return_volatility")
    if task.operation == "rate_sensitivity":
        notes.add("sampled_rate_sensitivity")
    if task.operation == "effective_duration":
        notes.add("symmetric_repricing_duration")
    if isinstance(task, Pair | RiskWindow | StructuredWindow) and task.decimal_places is not None:
        notes.add("rounded_half_even")
    return frozenset(notes)


def _numeric(task: ChartTask, given: Result, expected: Result) -> bool:
    if given.model_dump(exclude={"quantity"}) != expected.model_dump(exclude={"quantity"}):
        return False
    if given.quantity is None or expected.quantity is None:
        return given.quantity is expected.quantity
    if given.quantity.unit != expected.quantity.unit:
        return False
    if isinstance(task, Observation) or (
        isinstance(task, Pair | RiskWindow | StructuredWindow) and task.decimal_places is not None
    ):
        return given.quantity.value == expected.quantity.value
    return number(given.quantity.value) == number(expected.quantity.value)


def _quality(selected: _Selected, given: Statement, expected: Expected) -> tuple[bool, tuple[str, ...]]:
    cells = set()
    sources = set()
    for item in given.evidence:
        key = item.cell.key()
        if key in cells or key not in selected.citations.get(item.evidence_id, ()):
            return False, ()
        cells.add(key)
        sources.add(selected.sources[item.evidence_id])
    if cells != expected.cells:
        return False, ()
    return True, tuple(sorted(sources))


def _verdict(value: bool) -> Verdict:
    return "passed" if value else "failed"


def _item(selected: _Selected, task: ChartTask, given: ResponseItem | None) -> tuple[ItemScore, bool]:
    try:
        expected = selected.evaluate(task)
    except _Unavailable as error:
        if given is None:
            return ItemScore(
                id=task.id, state="missing", coverage="failed", abstention="failed", reason=error.reason
            ), False
        right = isinstance(given, Abstention) and given.reason == error.reason
        state: ItemState = (
            "abstained_rightly" if right else "abstained_wrongly" if isinstance(given, Abstention) else "rejected"
        )
        return ItemScore(
            id=task.id,
            state=state,
            coverage="passed",
            abstention=_verdict(right),
            reason=error.reason,
        ), False
    if given is None:
        return ItemScore(id=task.id, state="missing", coverage="failed"), True
    if isinstance(given, Abstention):
        return ItemScore(id=task.id, state="abstained_wrongly", coverage="passed", abstention="failed"), True
    numeric = _numeric(task, given.result, expected.result)
    semantic = given.meaning == expected.meaning
    evidence, sources = _quality(selected, given, expected)
    uncertainty = len(given.uncertainty) == len(expected.uncertainty) and set(given.uncertainty) == expected.uncertainty
    return ItemScore(
        id=task.id,
        state="accepted" if all((numeric, semantic, evidence, uncertainty)) else "rejected",
        numeric=_verdict(numeric),
        semantic=_verdict(semantic),
        evidence=_verdict(evidence),
        uncertainty=_verdict(uncertainty),
        coverage="passed",
        source_ids=sources,
    ), True


def score(reference: Reference, authority: ChartAuthority, response: Response, *, now: str) -> dict[str, Any]:
    """Score only the pinned tasks. A candidate cannot split them, change them, or choose its own rubric."""
    selected = _Selected(reference, authority, now)
    if response.plan_digest != selected.plan_digest:
        raise EvalError("chart_response_mismatch")
    given = {item.id: item for item in response.items}
    rows = []
    answerable = 0
    for task in selected.plan.tasks:
        item, decidable = _item(selected, task, given.pop(task.id, None))
        rows.append(item)
        answerable += decidable
    rows.extend(ItemScore(id=key, state="extra", coverage="failed") for key in sorted(given))
    states = Counter(row.state for row in rows)
    accepted = states["accepted"]
    all_right = accepted + states["abstained_rightly"] == len(rows)
    state = ("passed" if answerable else "abstained") if all_right else "failed"
    rule = RISK_RULE if any(isinstance(task, RiskWindow) for task in selected.plan.tasks) else RULE
    if (
        selected.plan.kind in _STRUCTURED_VIEWS
        or selected.question.intent == "forecast"
        or any(
            isinstance(task, StructuredWindow) or task.operation in ("rate_change_pp", "sampled_inflections")
            for task in selected.plan.tasks
        )
    ):
        rule = STRUCTURED_RULE
    return {
        "rule": rule,
        "state": state,
        "integration": selected.view.scope.integration.value,
        "qualifies": "nothing",
        "question_digest": selected.plan.question_digest,
        "plan_digest": selected.plan_digest,
        "view_digest": authority.view_digest,
        "evidence_digest": authority.evidence_digest,
        "authority_digest": digest(authority.to_wire()),
        "response_digest": digest(response.to_wire()),
        "checked_at": now,
        "answerable": answerable,
        "accepted": accepted,
        "false_claims": states["rejected"] + sum(isinstance(item, Statement) for item in given.values()),
        "correct_abstentions": states["abstained_rightly"],
        "dimensions": {
            name: dict(sorted(Counter(getattr(row, name) for row in rows).items()))
            for name in ("numeric", "semantic", "evidence", "coverage", "uncertainty", "abstention")
        },
        "scores": [row.to_wire() for row in rows],
    }
