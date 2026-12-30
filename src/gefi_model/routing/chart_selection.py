"""Resolve chart selectors against the pinned metadata without reading display labels as intent."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise

from gefi_model.contracts.chart import ChartQuestion, ChartSeries, ChartView, RowRange
from gefi_model.routing import consistency
from gefi_model.routing.chart_types import Operation

_MODEL = re.compile(r"(?<![\w-])gf[ -]?m[0-9]{2,3}(?![\w-])")
_VERSION = re.compile(r"\bversion\s+v?([0-9][a-z0-9.\-]*|[a-z][a-z0-9.\-]*)\b")
_VIEW = re.compile(r"\b(?:chart|view)\s+(?:id\s+)?['\x22]([^'\x22]{1,128})['\x22]|\b(?:chart|view)\s+id\s+([\w.\-]+)")
_NAMED_SERIES = re.compile(r"\bseries\s+['\x22]([^'\x22]{1,128})['\x22]|\bseries\s+id\s+([\w.\-]+)")
_SCENARIO = re.compile(r"\b(scenario)\s+(?:id\s+)?['\x22]([^'\x22]{1,128})['\x22]|\b(scenario)\s+id\s+([\w.\-]+)")
_CATEGORY_AXIS = re.compile(r"\b(?:by category|category axis|ordinal axis)\b")
_UNIT = re.compile(r"\bunit\s+([a-z][a-z0-9_-]*)\b")
_CATEGORY = re.compile(r"\bcategory\s+['\x22]([^'\x22]{1,128})['\x22]")
_DATE = re.compile(r"(?<![\w-])[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?(?![\w-])")
_TENOR = re.compile(r"(?<![\w-])(-?[0-9]{1,9})[ -]?(days?|months?|years?)(?!\w)")
_ENDPOINT = re.compile(r"\b(?:first|last)(?:\s+(?:row|point|observation|date|tenor))?\b")
_DATE_AXIS = re.compile(r"\b(?:over time|by date|date axis|chronolog\w*|timeline|time trend)\b")
_MATURITY_AXIS = re.compile(r"\b(?:by maturity|by tenor|maturity axis|tenor axis|tenors?|maturit(?:y|ies))\b")
_RELATIVE_WINDOW = re.compile(
    r"\b(?:before|after|since|until|previous|recent|yesterday|today|latest|weekly|monthly|quarterly|daily)\b"
)
_RATE_UNITS = re.compile(r"\b(?:basis points?|bps|bp|percentage points?|percent(?:age)?|per cent)\b|%")
_CURRENCIES = frozenset(code.lower() for code in consistency.MINOR_DIGITS)
_ORDINARY_CODES = {"all", "cup", "mad", "pen", "top", "try"}
_CURRENCY = re.compile(
    r"\b(?:" + "|".join(sorted(_CURRENCIES - _ORDINARY_CODES)) + r"|euros?|dollars?|yen|sterling|cents?)\b|[$€£¥]"
)
_QUOTED = re.compile(r"[\x22]")
_RESERVED = frozenset(
    """
actual actuals all and at baseline calculate case chart choose compare comparison compute currency date day
days describe description difference display first forecast from growth higher highest invert inversion last
level lower lowest maximum minimum model month months observed open over predict quote range rate read recorded
result scenario second select selected series show slope spread summary tenor then time trend unit value values
version view versus why year yield
""".split()  # noqa: SIM905 - readable identifier exclusions
)
_UNIT_CODE = {
    "percent": "percent",
    "percentage": "percent",
    "per cent": "percent",
    "%": "percent",
    "bp": "basis_points",
    "bps": "basis_points",
    "basis point": "basis_points",
    "basis points": "basis_points",
    "percentage point": "percentage_points",
    "percentage points": "percentage_points",
}
_MONEY = {"€": "EUR", "euro": "EUR", "euros": "EUR", "£": "GBP", "sterling": "GBP", "¥": "JPY", "yen": "JPY"}


class Clarify(Exception):
    """Only a stable code reaches the response. The user's text stays at its own boundary."""


@dataclass(frozen=True)
class Selection:
    text: str
    series: tuple[ChartSeries, ...]
    rows: RowRange
    positions: tuple[tuple[int, ...], ...]
    units: tuple[str, ...]

    @property
    def coordinates(self) -> tuple[int, ...]:
        return tuple(rows[0] for rows in self.positions) if all(len(rows) == 1 for rows in self.positions) else ()


def _consume(text: str, spans: list[tuple[int, int]]) -> str:
    pieces = list(text)
    for start, stop in spans:
        pieces[start:stop] = [" "] * (stop - start)
    return "".join(pieces)


def parse(text: str, question: ChartQuestion, view: ChartView) -> Selection:
    spans: list[tuple[int, int]] = []
    for hit in _MODEL.finditer(text):
        if hit[0].replace("-", "").replace(" ", "") != question.scope.model.id.lower().replace("-", ""):
            raise Clarify("chart_model_differs")
        spans.append(hit.span())
    for hit in _VERSION.finditer(text):
        if hit[1] != question.scope.model.version.lower():
            raise Clarify("chart_model_version_differs")
        spans.append(hit.span())
    for hit in _VIEW.finditer(text):
        if (hit[1] or hit[2]) != view.view_id.lower():
            raise Clarify("chart_view_differs")
        spans.append(hit.span())
    text = _consume(text, spans)

    available = {item.id.lower(): item for item in view.series}
    allowed = {key.lower() for key in question.series}
    named: list[tuple[int, str]] = []
    spans = []
    for hit in _NAMED_SERIES.finditer(text):
        name = hit[1] or hit[2]
        if name not in allowed:
            raise Clarify("chart_series_unavailable")
        named.append((hit.start(), name))
        spans.append(hit.span())
    for hit in _SCENARIO.finditer(text):
        scenario = hit[2] or hit[4]
        matches = [item.id.lower() for item in view.series if (item.scenario or "").lower() == scenario]
        if len(matches) != 1 or matches[0] not in allowed:
            raise Clarify("chart_scenario_unresolved")
        named.append((hit.start(), matches[0]))
        spans.append((hit.end(1 if hit[1] else 3), hit.end()))
    text = _consume(text, spans)

    # Model-registered identifiers can be used as data selectors. Untrusted display labels are never matched.
    spans = []
    names = {name for name in available if name not in _RESERVED and re.fullmatch(r"[a-z][a-z0-9_-]*", name)}
    if names:
        by_id = re.compile(
            r"(?<![\w-])(?:" + "|".join(map(re.escape, sorted(names, key=lambda x: (-len(x), x)))) + r")(?![\w-])"
        )
        for hit in by_id.finditer(text):
            if hit[0] not in allowed:
                raise Clarify("chart_series_unavailable")
            named.append((hit.start(), hit[0]))
            spans.append(hit.span())
    text = _consume(text, spans)

    picked = tuple(available[name] for name in dict.fromkeys(name for _, name in sorted(named))) or tuple(
        available[name.lower()] for name in question.series
    )
    if not picked:
        raise Clarify("chart_series_unresolved")
    if (
        (_DATE_AXIS.search(text) and view.axis.kind != "date")
        or (_MATURITY_AXIS.search(text) and view.axis.kind != "maturity")
        or (_CATEGORY_AXIS.search(text) and view.axis.kind not in ("category", "ordinal"))
    ):
        raise Clarify("chart_axis_differs")
    text, rows, positions = _coordinates(text, question, view)
    text = _CATEGORY_AXIS.sub(" ", _MATURITY_AXIS.sub(" ", _DATE_AXIS.sub(" ", text)))
    # Preserve the operation when percent specifies how a change should be expressed.
    text = re.sub(r"(?:\bpercent(?:age)?|%)\s*change\b", "growth rate", text)
    text = re.sub(r"\bgrowth in percent\b", "growth rate", text)
    units = [hit[1] for hit in _UNIT.finditer(text)]
    text = _UNIT.sub(" ", text)
    declared = re.compile(r"\bcurrency\s+([a-z]{3})\b")
    for hit in declared.finditer(text):
        if hit[1] not in _CURRENCIES:
            raise Clarify("chart_currency_unresolved")
        units.append(hit[1].upper())
    text = declared.sub(" ", text)
    for hit in _CURRENCY.finditer(text):
        raw = hit[0]
        if raw in ("$", "dollar", "dollars", "cent", "cents"):
            raise Clarify("chart_currency_unresolved")
        units.append(_MONEY.get(raw, raw.upper()))
    units.extend(_UNIT_CODE[hit[0]] for hit in _RATE_UNITS.finditer(text))
    text = _RATE_UNITS.sub(" ", _CURRENCY.sub(" ", text))
    if _QUOTED.search(text):
        raise Clarify("chart_constraint_unrecognized")
    return Selection(text, picked, rows, positions, tuple(dict.fromkeys(units)))


def _coordinates(
    text: str, question: ChartQuestion, view: ChartView
) -> tuple[str, RowRange, tuple[tuple[int, ...], ...]]:
    if _RELATIVE_WINDOW.search(text):
        raise Clarify("chart_period_unresolved")
    found: list[tuple[int, int, tuple[int, ...]]] = []
    labels = {
        row.axis.lower(): view.row_range.start + index
        for index, row in enumerate(view.rows)
        if question.rows.start <= view.row_range.start + index < question.rows.stop
    }
    if len(labels) != question.rows.stop - question.rows.start:
        raise Clarify("chart_period_unresolved")
    for hit in _CATEGORY.finditer(text):
        if view.axis.kind not in ("category", "ordinal"):
            raise Clarify("chart_axis_differs")
        if hit[1] not in labels:
            raise Clarify("chart_period_unresolved")
        found.append((*hit.span(), (labels[hit[1]],)))
    for hit in _DATE.finditer(text):
        if view.axis.kind != "date":
            raise Clarify("chart_axis_differs")
        matched = tuple(
            index
            for label, index in labels.items()
            if label == hit[0] or (len(hit[0]) == 7 and label.startswith(hit[0] + "-"))
        )
        if not matched:
            raise Clarify("chart_period_unresolved")
        found.append((*hit.span(), matched))
    for hit in _TENOR.finditer(text):
        if view.axis.kind != "maturity":
            raise Clarify("chart_axis_differs")
        if hit[2].rstrip("s") != view.axis.unit.rstrip("s"):
            raise Clarify("chart_axis_unit_unresolved")
        if hit[1] not in labels:
            raise Clarify("chart_period_unresolved")
        found.append((*hit.span(), (labels[hit[1]],)))
    for hit in _ENDPOINT.finditer(text):
        coordinate = question.rows.start if hit[0].startswith("first") else question.rows.stop - 1
        found.append((*hit.span(), (coordinate,)))
    if not found:
        return text, question.rows, ()
    # Overlapping selectors such as a date inside an explicitly quoted category are ambiguous.
    found.sort()
    if len(found) > 2 or any(a[1] > b[0] for a, b in pairwise(found)):
        raise Clarify("chart_period_unresolved")
    all_rows = tuple(row for _, _, rows in found for row in rows)
    return (
        _consume(text, [(start, stop) for start, stop, _ in found]),
        RowRange(start=min(all_rows), stop=max(all_rows) + 1),
        tuple(rows for _, _, rows in found),
    )


def check_units(selected: Selection, operation: Operation) -> None:
    if any(item.unit is None for item in selected.series):
        raise Clarify("chart_unit_unresolved")
    units = {item.unit for item in selected.series}
    if len(units) > 1 and operation != "spread_bp":
        raise Clarify("chart_units_incomparable")
    if operation in ("spread_bp", "curve_inversion") and any(
        item.unit is None or item.unit.code not in ("basis_points", "percent", "ratio") for item in selected.series
    ):
        raise Clarify("chart_units_incomparable")
    if operation == "spread_bp":
        matching = {"basis_points"}
    elif operation == "percent_change":
        matching = {"percent"}
    else:
        matching = {unit.currency or unit.code for unit in units if unit is not None}
    if set(selected.units) - matching:
        raise Clarify("chart_unit_differs")
