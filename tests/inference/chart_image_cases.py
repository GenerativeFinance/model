"""Public chart families rendered as local PNGs with synthetic OCR fixtures."""

from __future__ import annotations

import hashlib
import struct
import zlib
from dataclasses import dataclass
from typing import Literal

from gefi_model.adapters.inference.chart_image.records import (
    Axis,
    Box,
    Candle,
    Form,
    Layout,
    Legend,
    LocalImage,
    Mark,
    Panel,
    Question,
    Scope,
    Table,
    TableCell,
    TableRef,
    Tick,
)
from gefi_model.canonical import digest

PIN = "cc38353703a7134e98afc50ff41cb3a9e31203db"
RGB = tuple[int, int, int]
GLYPHS = {
    "0": (7, 5, 5, 5, 7),
    "1": (2, 6, 2, 2, 7),
    "2": (7, 1, 7, 4, 7),
    "3": (7, 1, 7, 1, 7),
    "4": (5, 5, 7, 1, 1),
    "5": (7, 4, 7, 1, 7),
    "6": (7, 4, 7, 5, 7),
    "7": (7, 1, 2, 2, 2),
    "8": (7, 5, 7, 5, 7),
    "9": (7, 5, 7, 1, 7),
    "-": (0, 0, 7, 0, 0),
    "U": (5, 5, 5, 5, 7),
    "S": (7, 4, 7, 1, 7),
    "D": (6, 5, 5, 5, 6),
    "A": (2, 5, 7, 5, 5),
    "B": (6, 5, 6, 5, 6),
    "R": (6, 5, 6, 5, 5),
}


def chunk(name: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


class Raster:
    def __init__(self, width: int, height: int, background: RGB) -> None:
        self.width, self.height = width, height
        self.pixels = bytearray(bytes(background) * (width * height))

    def rect(self, left: int, top: int, right: int, bottom: int, colour: RGB) -> None:
        left, right = max(0, left), min(self.width, right)
        if right <= left:
            return
        stripe = bytes(colour) * (right - left)
        for y in range(max(0, top), min(self.height, bottom)):
            base = (y * self.width + left) * 3
            self.pixels[base : base + len(stripe)] = stripe

    def text(self, x: int, y: int, value: str, weight: int, colour: RGB) -> None:
        for index, character in enumerate(value):
            if character not in GLYPHS:
                continue
            for line, mask in enumerate(GLYPHS[character]):
                for column in range(3):
                    if mask & (1 << (2 - column)):
                        left = x + index * 4 * weight + column * weight
                        top = y + line * weight
                        self.rect(left, top, left + weight, top + weight, colour)

    def line(self, a: tuple[int, int], b: tuple[int, int], colour: RGB) -> None:
        n = max(abs(a[0] - b[0]), abs(a[1] - b[1]), 1)
        for j in range(n + 1):
            x = a[0] + (b[0] - a[0]) * j // n
            y = a[1] + (b[1] - a[1]) * j // n
            self.rect(x, y, x + 1, y + 1, colour)

    def png(self, compression: int) -> bytes:
        stride = self.width * 3
        scan = b"".join(b"\x00" + self.pixels[j : j + stride] for j in range(0, len(self.pixels), stride))
        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scan, compression))
            + chunk(b"IEND", b"")
        )


@dataclass(frozen=True)
class Family:
    name: str
    split: Literal["development", "held_out"]
    value: int
    form: Form
    logarithmic: bool = False
    dual: bool = False
    inverted: bool = False
    multipanel: bool = False
    truncated: bool = False


FAMILIES = (
    Family("development-line", "development", 60, "line"),
    Family("development-dual", "development", 42, "bar", dual=True),
    Family("held-bar", "held_out", 75, "bar", inverted=True),
    Family("held-log", "held_out", 10, "line", logarithmic=True),
    Family("held-candle", "held_out", 80, "candlestick"),
    Family("held-panels", "held_out", 65, "line", dual=True, multipanel=True),
    Family("held-truncated", "held_out", 75, "bar", truncated=True),
)


@dataclass
class FixtureOCR:
    layout: Layout
    calls: int = 0

    def read(self, image: LocalImage) -> bytes:
        self.calls += 1
        assert image.width > 0
        return self.layout.model_dump_json().encode()


@dataclass
class FixtureTables:
    table: Table
    allowed: bool = True
    calls: int = 0

    def open(self, reference: TableRef) -> Table | None:
        self.calls += 1
        return self.table if self.allowed else None


@dataclass(frozen=True)
class Fixture:
    image: bytes
    layout: Layout
    ref: TableRef
    table: Table
    queries: tuple[Question, ...]
    family: Family


def render(
    family: Family,
    width: int = 320,
    height: int = 240,
    *,
    alternate: bool = False,
    cropped: bool = False,
) -> Fixture:
    background: RGB = (24, 28, 36) if alternate else (249, 249, 246)
    ink: RGB = (230, 230, 233) if alternate else (24, 28, 36)
    colours: tuple[RGB, ...] = ((217, 72, 81), (64, 193, 103)) if alternate else ((64, 193, 103), (217, 72, 81))
    raster = Raster(width, height, background)
    panels = []
    cells = []
    queries = []
    split = height // (2 if family.multipanel else 1)
    for i in range(height // split if family.multipanel else 1):
        if i >= 2:
            break
        panel_id = f"panel-{i}"
        left, right = width // 6, width * 5 // 6
        top, bottom = i * split + split // 5, i * split + split * 4 // 5
        extent = (bottom - top - 4) // 2 * 2
        y_ticks = (top + 2, top + 2 + extent // 2, top + 2 + extent)
        x_ticks = tuple(left + (right - left) * part // 4 for part in (1, 2, 3))
        labels = ("2026-03-01", "2026-03-02", "2026-03-03")
        plot = Box(left=left, right=right, top=top, bottom=bottom)
        raster.line((left, top), (left, bottom), ink)
        raster.line((left, bottom), (right, bottom), ink)
        for x, label in zip(x_ticks, labels, strict=True):
            raster.text(x - 5, bottom + 3, label[-2:], 1 if alternate else 2, ink)
        axes, legends, marks, candles = [], [], [], []
        for j in range(2 if family.dual else 1):
            axis_id, series = f"axis-{j}", f"series-{j}"
            unit = "USD" if j == 0 else "bp"
            title = "Value" if j == 0 else "Spread"
            label = "A" if j == 0 else "B"
            legend_x = left + j * 38
            legend = Box(left=legend_x, top=top - 14, right=legend_x + 28, bottom=top - 3)
            raster.rect(legend.left, legend.top, legend.left + 5, legend.bottom, colours[j])
            raster.text(legend.left + 8, legend.top, label, 1 if alternate else 2, ink)
            legends.append(Legend(series=series, label=label, axis=axis_id, swatch=f"colour-{j}", box=legend))
            high = 100 if j == 0 else 200
            low = high // 2 if family.truncated else 0
            midpoint = (high + low) // 2
            ticks = (
                (100, 10, 1)
                if family.logarithmic
                else ((low, midpoint, high) if family.inverted else (high, midpoint, low))
            )
            axis = Axis(
                id=axis_id,
                title=title,
                unit=unit,
                scale="log" if family.logarithmic else "linear",
                ticks=tuple(Tick(at=y, text=str(n)) for y, n in zip(y_ticks, ticks, strict=True)),
            )
            axes.append(axis)
            for y, value in zip(y_ticks, ticks, strict=True):
                raster.text(left - 20 if j == 0 else right + 3, y - 2, str(value), 1 if alternate else 2, ink)
            val = family.value if j == 0 else family.value * 2
            y = (
                y_ticks[1]
                if family.logarithmic
                else y_ticks[0] + round(extent * (val - low if family.inverted else high - val) / (high - low))
            )
            if family.form == "bar":
                raster.rect(x_ticks[1] - 4 + 8 * j, y, x_ticks[1] + 4 + 8 * j, y_ticks[-1], colours[j])
            elif family.form == "candlestick":
                start = y_ticks[0]
                prices = tuple(start + round(extent * frac) for frac in (0.13, 0.20, 0.45, 0.60))
                wick_top, body_top, body_bottom, wick_bottom = prices
                raster.line((x_ticks[1], wick_top), (x_ticks[1], wick_bottom), colours[j])
                raster.rect(x_ticks[1] - 3, body_top, x_ticks[1] + 4, body_bottom, colours[j])
                candles.append(
                    Candle(
                        series=series,
                        x=x_ticks[1],
                        wick_top=wick_top,
                        body_top=body_top,
                        body_bottom=body_bottom,
                        wick_bottom=wick_bottom,
                        close_at="screen_top",
                        error_pixels=2,
                    )
                )
            else:
                raster.line((x_ticks[0], min(y + 8, bottom - 2)), (x_ticks[1], y), colours[j])
                raster.line((x_ticks[1], y), (x_ticks[2], min(y + 9, bottom - 2)), colours[j])
            if family.form != "candlestick":
                marks.append(Mark(series=series, x=x_ticks[1], y=y, error_pixels=2))
            fields_values: tuple[tuple[Literal["value", "open", "high", "low", "close"], int], ...] = (
                (("open", 55), ("high", 87), ("low", 40), ("close", 80))
                if family.form == "candlestick"
                else (("value", val),)
            )
            for field, value in fields_values:
                query = Question(panel=panel_id, series=series, row=labels[1], field=field)
                queries.append(query)
                cells.append(
                    TableCell(
                        **query.model_dump(),
                        label=label,
                        unit=unit,
                        axis=axis_id,
                        axis_title=title,
                        x_title="Date",
                        scale="log" if family.logarithmic else "linear",
                        value=f"{value}.00",
                        source_sha256=digest(["synthetic-row", family.name]),
                        source_row=f"{panel_id}/{series}/{field}",
                    )
                )
        panels.append(
            Panel(
                id=panel_id,
                form=family.form,
                plot=plot,
                x_axis=Axis(
                    id="time",
                    title="Date",
                    unit=None,
                    scale="category",
                    ticks=tuple(Tick(at=x, text=v) for x, v in zip(x_ticks, labels, strict=True)),
                ),
                y_axes=tuple(axes),
                legends=tuple(legends),
                marks=tuple(marks),
                candles=tuple(candles),
                cropped=cropped,
            )
        )
    if cropped:
        raster.rect(0, 0, width // 2, height // 4, background)
    image = raster.png(1 if alternate else 9)
    layout = Layout(image_sha256=hashlib.sha256(image).hexdigest(), panels=tuple(panels))
    scope = Scope(
        tenant="synthetic", chart=family.name, product_revision=PIN, authority_revision=digest("fixture authority")
    )
    table = Table(scope=scope, cells=tuple(cells))
    return Fixture(image, layout, TableRef(scope=scope, table_sha256=table.identity()), table, tuple(queries), family)
