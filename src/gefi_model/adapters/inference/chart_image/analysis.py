"""Qualify pixel estimates and reconcile them with an independently authorized native table."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from fractions import Fraction
from itertools import pairwise
from typing import Literal

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.errors import ContractError

from .png import ImageRefusal, check, open_png
from .records import (
    OCR,
    Axis,
    Box,
    Estimate,
    Finding,
    Layout,
    Legend,
    Panel,
    Question,
    Table,
    TableCell,
    TableRef,
    Tables,
)

MAX_LAYOUT_BYTES = 1024 * 1024
_CTX = Context(prec=48)
_NUMERIC = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:(?:\.[0-9]{1,14})?(?:[eE][+-]?[0-9]{1,2})?|/[1-9][0-9]{0,17})")
Path = Literal["image_only", "table_only", "combined"]


@dataclass(frozen=True)
class Visual:
    layout: Layout
    width: int
    height: int
    problems: tuple[str, ...]


def _inside(box: Box, width: int, height: int) -> bool:
    return box.right <= width and box.bottom <= height


def _overlap(a: Box, b: Box) -> bool:
    return a.left < b.right and b.left < a.right and a.top < b.bottom and b.top < a.bottom


def analyze(png: bytes, ocr: OCR) -> Visual:
    image = open_png(png)
    content = ocr.read(image)
    check(type(content) is bytes and len(content) <= MAX_LAYOUT_BYTES, "chart_layout_bytes_limit")
    try:
        # The strict parser catches duplicate fields before the typed layout sees the bytes.
        layout = Layout.model_validate_json(canonical_bytes(strict_loads(content)))
    except (ContractError, ValidationError):
        raise ImageRefusal("chart_layout_invalid") from None
    check(layout.image_sha256 == image.sha256, "chart_image_identity_mismatch")
    problems: set[str] = set()
    if layout.unattributed_text:
        problems.add("chart_unattributed_text")
    if len({panel.id for panel in layout.panels}) != len(layout.panels):
        problems.add("chart_panel_ambiguous")
    bounds: list[Box] = []
    for panel in layout.panels:
        plot = panel.plot
        if plot is None or panel.cropped:
            problems.add("chart_plot_incomplete")
        elif not _inside(plot, image.width, image.height) or any(_overlap(plot, b) for b in bounds):
            problems.add("chart_plot_ambiguous")
        if plot is not None:
            bounds.append(plot)
        if panel.form == "unsupported" and plot is not None:
            problems.add("chart_form_unsupported")
        if (panel.form == "candlestick" and panel.marks) or (panel.form != "candlestick" and panel.candles):
            problems.add("chart_mark_ambiguous")
        if any(not _inside(legend.box, image.width, image.height) for legend in panel.legends):
            problems.add("chart_legend_ambiguous")
    return Visual(layout, image.width, image.height, tuple(sorted(problems)))


def _exact(text: str) -> Fraction:
    # Bound spelling before parsing to exclude locale guesses and extreme representations.
    check(_NUMERIC.fullmatch(text) is not None, "chart_axis_tick_invalid")
    try:
        value = Fraction(text)
    except (ValueError, ZeroDivisionError, OverflowError):
        raise ImageRefusal("chart_axis_tick_invalid") from None
    check(abs(value) <= 10**15, "chart_axis_tick_invalid")
    return value


def _number(text: str) -> Decimal:
    value = _exact(text)
    return _CTX.divide(Decimal(value.numerator), Decimal(value.denominator))


def _axis(panel: Panel, series: str) -> tuple[Axis, Legend]:
    legends = panel.legends
    check(
        len({entry.series for entry in legends}) == len(legends)
        and len({entry.label.casefold() for entry in legends}) == len(legends)
        and len({entry.swatch for entry in legends}) == len(legends)
        and not any(_overlap(a.box, b.box) for i, a in enumerate(legends) for b in legends[i + 1 :]),
        "chart_legend_ambiguous",
    )
    legend = next((row for row in legends if row.series == series), None)
    if legend is None:
        raise ImageRefusal("chart_legend_unmatched")
    by_id = {axis.id: axis for axis in panel.y_axes}
    if len(by_id) != len(panel.y_axes) or legend.axis not in by_id:
        raise ImageRefusal("chart_axis_ambiguous")
    return by_id[legend.axis], legend


@dataclass(frozen=True)
class Calibration:
    axis: Axis
    first_at: int
    last_at: int
    first: Decimal
    last: Decimal

    def transform(self, at: int) -> Decimal:
        return _CTX.add(
            self.first,
            _CTX.divide(
                _CTX.multiply(_CTX.subtract(self.last, self.first), at - self.first_at), self.last_at - self.first_at
            ),
        )

    def estimate(self, y: int, error: int) -> Estimate:
        # Add one pixel for tick fitting. Interpolation only, with outward-rounded textual endpoints.
        top, bottom = y - error - 1, y + error + 1
        check(self.first_at <= top < bottom <= self.last_at, "chart_pixel_outside_calibration")
        low, high = sorted((self.transform(top), self.transform(bottom)))
        if self.axis.scale == "log":
            low, high = _CTX.exp(low), _CTX.exp(high)
        unit = self.axis.unit
        if not unit:
            raise ImageRefusal("chart_unit_unknown")
        return Estimate(
            unit=unit,
            low=str(low.quantize(Decimal("1e-12"), rounding=ROUND_FLOOR, context=_CTX)),
            high=str(high.quantize(Decimal("1e-12"), rounding=ROUND_CEILING, context=_CTX)),
        )


def _calibrate(axis: Axis, plot: Box) -> Calibration:
    check(axis.title and axis.unit, "chart_axis_metadata_missing")
    check(axis.scale in {"linear", "log"}, "chart_scale_unknown")
    ticks = sorted(axis.ticks, key=lambda x: x.at)
    check(
        len(ticks) >= 3
        and plot.top <= ticks[0].at
        and ticks[-1].at + 1 <= plot.bottom
        and len({t.at for t in ticks}) == len(ticks),
        "chart_ticks_insufficient",
    )
    values = [_number(t.text) for t in ticks]
    check(
        all(a < b for a, b in pairwise(values)) or all(a > b for a, b in pairwise(values)),
        "chart_ticks_ambiguous",
    )
    if axis.scale == "log":
        check(all(value > 0 for value in values), "chart_log_nonpositive")
        values = [_CTX.ln(value) for value in values]
    fitted = Calibration(axis, ticks[0].at, ticks[-1].at, values[0], values[-1])
    per_pixel = abs(_CTX.divide(_CTX.subtract(values[-1], values[0]), ticks[-1].at - ticks[0].at))
    check(
        all(
            abs(_CTX.subtract(fitted.transform(tick.at), value)) <= per_pixel
            for tick, value in zip(ticks[1:-1], values[1:-1], strict=True)
        ),
        "chart_scale_inconsistent",
    )
    return fitted


def _estimation(visual: Visual, query: Question) -> tuple[Estimate, Axis, Legend, str]:
    if visual.problems:
        raise ImageRefusal(visual.problems[0])
    panel = next((p for p in visual.layout.panels if p.id == query.panel), None)
    if panel is None or panel.plot is None:
        raise ImageRefusal("chart_panel_unmatched")
    x_axis = panel.x_axis
    if x_axis is None or x_axis.scale != "category" or x_axis.title is None:
        raise ImageRefusal("chart_x_axis_unknown")
    check(len({t.text for t in x_axis.ticks}) == len(x_axis.ticks), "chart_x_axis_ambiguous")
    candidates = tuple(t for t in x_axis.ticks if t.text == query.row)
    check(len(candidates) == 1, "chart_row_unmatched")
    tick = candidates[0]
    axis, legend = _axis(panel, query.series)
    fitted = _calibrate(axis, panel.plot)
    y: int
    if panel.form == "candlestick":
        matches = [
            item for item in panel.candles if item.series == query.series and abs(item.x - tick.at) <= item.error_pixels
        ]
        check(len(matches) == 1 and query.field != "value", "chart_candle_ambiguous")
        item = matches[0]
        if query.field in {"open", "close"}:
            close_at = item.close_at
            check(close_at is not None and item.body_top < item.body_bottom, "chart_candle_direction_unknown")
            y = item.body_top if (close_at == "screen_top") == (query.field == "close") else item.body_bottom
        else:
            top_high = fitted.first > fitted.last
            y = item.wick_top if top_high == (query.field == "high") else item.wick_bottom
        check(panel.plot.top <= item.wick_top and item.wick_bottom < panel.plot.bottom, "chart_mark_outside_plot")
        x, error = item.x, item.error_pixels
    else:
        marks = [
            item for item in panel.marks if item.series == query.series and abs(item.x - tick.at) <= item.error_pixels
        ]
        check(len(marks) == 1 and query.field == "value", "chart_mark_ambiguous")
        mark = marks[0]
        x, y, error = mark.x, mark.y, mark.error_pixels
    check(panel.plot.left <= x < panel.plot.right, "chart_mark_outside_plot")
    check(
        all(panel.plot.left <= t.at < panel.plot.right for t in x_axis.ticks)
        and all(t == tick or abs(x - t.at) > error for t in x_axis.ticks),
        "chart_row_ambiguous",
    )
    return fitted.estimate(y, error), axis, legend, x_axis.title


def _cell(table: Table | None, ref: TableRef, query: Question) -> TableCell:
    if table is None:
        raise ImageRefusal("chart_table_unavailable")
    check(table.scope == ref.scope and table.identity() == ref.table_sha256, "chart_table_identity_mismatch")
    match = next(
        (
            cell
            for cell in table.cells
            if (cell.panel, cell.series, cell.row, cell.field) == (query.panel, query.series, query.row, query.field)
        ),
        None,
    )
    if match is None or match.value is None:
        raise ImageRefusal("chart_cell_missing")
    _exact(match.value)
    return match


def resolve(
    query: Question, *, visual: Visual | None = None, reference: TableRef | None = None, tables: Tables | None = None
) -> Finding:
    """An exact value can be attributed only to an authorized table, never to the pixel estimate."""
    path: Path = "combined" if visual and reference else "image_only" if visual else "table_only"
    image_sha = visual.layout.image_sha256 if visual else None
    estimate = None
    visual_claim: tuple[Axis, Legend, str] | None = None
    try:
        if visual is not None:
            estimate, axis, legend, x_title = _estimation(visual, query)
            visual_claim = (axis, legend, x_title)
            if reference is None:
                return Finding(path=path, status="estimate", estimate=estimate, image_sha256=image_sha)
        if reference is None or tables is None:
            raise ImageRefusal("chart_table_unavailable")
        row = _cell(tables.open(reference), reference, query)
        if visual_claim is not None and estimate is not None:
            axis, legend, x_title = visual_claim
            check(
                (row.axis, row.label, row.unit, row.scale, row.axis_title, row.x_title)
                == (axis.id, legend.label, axis.unit, axis.scale, axis.title, x_title),
                "chart_table_visual_mismatch",
            )
            value = row.value
            if value is None:
                raise ImageRefusal("chart_cell_missing")
            check(_exact(estimate.low) <= _exact(value) <= _exact(estimate.high), "chart_table_visual_mismatch")
        return Finding(
            path=path,
            status="table_cell",
            table_cell=row,
            estimate=estimate,
            table_sha256=reference.table_sha256,
            image_sha256=image_sha,
        )
    except ImageRefusal as error:
        return Finding(path=path, status="abstain", reason=error.code, image_sha256=image_sha)
