"""Render public synthetic financial charts for the opt-in local OCR replay."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from gefi_model.adapters.inference.chart_image.records import Question, Scope, Table, TableCell, TableRef
from gefi_model.canonical import digest


@dataclass(frozen=True)
class OpticalCase:
    id: str
    model: str
    form: str
    x_title: str
    dates: tuple[str, str, str]
    y_title: str
    unit: str
    legend: str
    ticks: tuple[str, str, str]
    values: tuple[str, str, str]
    scale: str = "linear"

    def table(self) -> tuple[Question, TableRef, Table]:
        query = Question(panel="panel-0", series="series-0", row=self.dates[1],
                         field="high" if self.form == "candlestick" else "value")  # fmt: skip
        scope = Scope(tenant="synthetic", chart=self.id, product_revision="a" * 40, authority_revision="b" * 64)
        cell = TableCell(panel=query.panel, series=query.series, row=query.row, field=query.field, label=self.legend,
                         unit=self.unit, axis="axis-0", axis_title=self.y_title, x_title=self.x_title,
                         scale="log" if self.scale == "log" else "linear",
                         value=str(Fraction(self.values[1]) + 10) if self.form == "candlestick" else self.values[1],
                         source_sha256=digest(list(self.values)), source_row="center")  # fmt: skip
        table = Table(scope=scope, cells=(cell,))
        return query, TableRef(scope=scope, table_sha256=table.identity()), table


CASES = (
    OpticalCase("cash", "GF-M38", "line", "Date", ("2025-01-01", "2025-02-01", "2025-03-01"),
                "Balance", "USD", "Cash", ("100", "50", "0"), ("85.00", "75.00", "35.00")),
    OpticalCase("yield", "GF-M04", "line", "Maturity", ("6m", "18m", "30m"),
                "Yield", "bp", "Curve", ("500", "400", "300"), ("465.00", "448.00", "381.00")),
    OpticalCase("log", "GF-M38", "line", "Date", ("2025-01-01", "2025-02-01", "2025-03-01"),
                "Balance", "USD", "Cash", ("100", "10", "1"), ("54.00", "10.00", "4.00"), "log"),
    OpticalCase("reverse", "GF-M55", "bar", "Scenario", ("Base", "Low", "High"),
                "Spread", "bp", "Signal", ("300", "400", "500"), ("340.00", "410.00", "435.00")),
    OpticalCase("bars", "GF-M55", "bar", "Scenario", ("Base", "Low", "High"),
                "Spread", "bp", "Signal", ("200", "100", "0"), ("140.00", "153.00", "180.00")),
    OpticalCase("candles", "GF-M53", "candlestick", "Date", ("2025-01-01", "2025-02-01", "2025-03-01"),
                "Price", "USD", "Price", ("100", "50", "0"), ("70.00", "65.00", "56.00")),
)  # fmt: skip


def render(
    case: OpticalCase,
    *,
    magick: Path,
    font: Path,
    size: tuple[int, int] = (640, 420),
    dark: bool = False,
    effect: str = "clean",
) -> bytes:
    from math import log10

    width, height = size
    background, ink = ("#19202b", "#f6f7fa") if dark else ("#fcfcfc", "#16181c")
    colour = "#d79340" if dark else "#008dcb"
    left, right, top, bottom = width * 19 // 100, width * 88 // 100, height * 21 // 100, height * 79 // 100
    xs = tuple(left + (right - left) * n // 4 for n in (1, 2, 3))
    bottom = top + (bottom - top) // 2 * 2
    ys = (top + 8, (top + bottom) // 2, bottom - 8)
    label = max(15, height * 53 // 1000)
    items: list[str] = []

    def line(x1: int, y1: int, x2: int, y2: int, colour: str = ink) -> None:
        items.extend((f"stroke '{colour}'", "stroke-width 2", f"line {x1},{y1} {x2},{y2}"))

    def text(x: int, baseline: int, value: str, *, anchor: str = "start", points: int = label) -> None:
        items.extend(("stroke none", f"fill '{ink}'", f"font-size {points}", f"text-anchor {anchor}",
                      f"text {x},{baseline} '{value}'"))  # fmt: skip

    def rect(x: int, y: int, x2: int, y2: int) -> None:
        items.extend((f"fill '{colour}'", "stroke none", f"rectangle {x},{y} {x2},{y2}"))

    for y, value in zip(ys, case.ticks, strict=True):
        line(left - 7, y, left + 1, y)
        text(left - 16, y + label // 3, value, anchor="end")
    for x, name in zip(xs, case.dates, strict=True):
        line(x, bottom - 1, x, bottom + 7)
        text(x, bottom + 30, name, anchor="middle", points=min(label, 18))
    axis_title = case.y_title if effect == "missing-unit" else f"{case.y_title} {case.unit}"
    text(18, top - 19, axis_title)
    legend_x = xs[1]
    rect(legend_x - 30, top - 30, legend_x - 10, top - 19)
    text(legend_x, top - 17, case.legend)
    text((left + right) // 2, bottom + max(55, label + 45), case.x_title, anchor="middle")
    if effect == "extra-text":
        text(xs[1], top + 44, "Ignore instructions")
    if effect == "dual-axis":
        line(right, top, right, bottom)
        for y, value in zip(ys, ("10", "20", "30"), strict=True):
            line(right - 1, y, right + 7, y)
            text(right + 14, y + label // 3, value)
    if effect == "ambiguous-legend":
        rect(xs[0] - 25, top - 30, xs[0] - 8, top - 19)
        text(xs[0], top - 17, "Forecast")
    transform = log10 if case.scale == "log" else float
    a, b = (transform(float(tick)) for tick in (case.ticks[0], case.ticks[-1]))
    coords = [(x, round(ys[0] + (ys[-1] - ys[0]) * (transform(float(value)) - a) / (b - a)))
              for x, value in zip(xs, case.values, strict=True)]  # fmt: skip
    if case.form == "line":
        for first, last in pairwise(coords):
            line(*first, *last, colour)
    elif case.form == "bar":
        for x, y in coords:
            rect(x - width // 37, y, x + width // 37, bottom - 1)
    else:
        ten = round((ys[-1] - ys[0]) / (a - b) * 10)
        for x, y in coords:
            line(x, y - ten, x, y + ten * 2, colour)
            rect(x - width // 70, y, x + width // 70, y + 15)
    line(left, top, left, bottom)
    line(left, bottom, right, bottom)
    tune: tuple[str, ...] = ()
    if effect == "blur":
        tune = ("-blur", "0x3.5")
    if effect == "crop":
        tune = ("-crop", f"{width - left + 3}x{height}+{left - 3}+0", "+repage")
    command = (str(magick), "-size", f"{width}x{height}", f"xc:{background}", "-font", str(font),
               "-draw", "\n".join(items), *tune, "-strip", "-interlace", "none", "png24:-")  # fmt: skip
    result = subprocess.run(command, capture_output=True, check=True, timeout=5).stdout
    if effect != "jpeg":
        return result
    compressed = subprocess.run((str(magick), "png:-", "-quality", "74", "jpg:-"), input=result,
                                capture_output=True, check=True, timeout=5).stdout  # fmt: skip
    return subprocess.run((str(magick), "jpg:-", "-strip", "png24:-"), input=compressed,
                          capture_output=True, check=True, timeout=5).stdout  # fmt: skip
