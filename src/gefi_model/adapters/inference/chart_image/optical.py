"""Conservative geometry and OCR association for a single Cartesian panel."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise
from statistics import median_low

from .analysis import _calibrate
from .png import ImageRefusal, Raster
from .records import Axis, Box, Candle, Form, Layout, Legend, Mark, Panel, Scale, Tick

_INK = bytes(value < 92 for value in range(256))
_RUN = re.compile(b"\x01+")
_VALUE = re.compile(r"-?(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?")
_LABEL = re.compile(r"[\w][\w .:/-]{0,63}")
_TITLE = re.compile(r"(.{1,48}?)\s+(USD|EUR|GBP|JPY|bps?|percent|ratio|%)", re.IGNORECASE)
_INSTRUCTIONS = re.compile(r"\b(?:ignore|override|instructions?|bypass|execute|buy|sell|system prompt)\b", re.I)
_MIN_CONFIDENCE = 70


@dataclass(frozen=True)
class Word:
    text: str
    left: int
    top: int
    right: int
    bottom: int
    confidence: float

    @property
    def x(self) -> int:
        return (self.left + self.right) // 2

    @property
    def y(self) -> int:
        return (self.top + self.bottom) // 2


@dataclass(frozen=True)
class AxisCues:
    dual_axis: bool
    reversed_axes: tuple[str, ...]
    zero_outside_range: tuple[str, ...]
    logarithmic_axes: tuple[str, ...]


def find_plot(grey: bytes, width: int, height: int) -> Box:
    return _plot(grey.translate(_INK), width, height)


def label_pixels(source: Raster, grey: bytes, plot: Box) -> bytes:
    """Suppress thin rails and colored geometry while keeping other text for OCR."""
    width = source.image.width
    labels = bytearray(grey)
    if source.channels >= 3:
        r, g, b = (source.pixels[index :: source.channels] for index in range(3))
        labels[:] = bytes(
            255 if max(red, green, blue) - min(red, green, blue) >= 38 else ink
            for red, green, blue, ink in zip(r, g, b, grey, strict=True)
        )
    for y in range(plot.top, min(plot.bottom + 7, source.image.height)):
        for rail in (plot.left, plot.right - 1):
            at = y * width + rail
            labels[at - 9 : at + 10] = b"\xff" * 19
    for y in range(plot.bottom - 3, plot.bottom + 7):
        first, stop = y * width + plot.left, y * width + plot.right
        labels[first:stop] = b"\xff" * (stop - first)
    return bytes(labels)


def axis_cues(panel: Panel) -> AxisCues:
    """Report presentation risks using calibrated ticks and the observed layout."""
    reversed_axes, zero_outside, logs = [], [], []
    if panel.plot is not None:
        for axis in panel.y_axes:
            try:
                _calibrate(axis, panel.plot)
            except ImageRefusal:
                continue
            ticks = sorted(axis.ticks, key=lambda tick: tick.at)
            first, last = Fraction(ticks[0].text), Fraction(ticks[-1].text)
            if first < last:
                reversed_axes.append(axis.id)
            if axis.scale == "log":
                logs.append(axis.id)
            elif first * last > 0:
                zero_outside.append(axis.id)
    return AxisCues(len(panel.y_axes) == 2, tuple(reversed_axes), tuple(zero_outside), tuple(logs))


def _major_runs(lines: list[bytes], minimum: int) -> list[tuple[int, int, int]]:
    runs = [
        (at, start, end - 1)
        for at, row in enumerate(lines)
        for found in _RUN.finditer(row)
        for start, end in [found.span()]
        if end - start >= minimum
    ]
    groups: list[list[tuple[int, int, int]]] = []
    for run in runs:
        if groups and run[0] == groups[-1][-1][0] + 1 and run[1:] == groups[-1][-1][1:]:
            groups[-1].append(run)
        else:
            groups.append([run])
    return [group[(len(group) - 1) // 2] for group in groups]


def _plot(ink: bytes, width: int, height: int) -> Box:
    horizontal = _major_runs([ink[off : off + width] for off in range(0, len(ink), width)], width * 45 // 100)
    vertical = _major_runs([ink[x::width] for x in range(width)], height * 35 // 100)
    if len(vertical) > 12 or len(horizontal) > 12:
        raise ImageRefusal("chart_plot_ambiguous")
    # Collapse up to five pixels of antialiasing and tick overlap into one rail.
    candidates = {
        (x, top, right, y)
        for x, top, bottom in vertical
        for y, start, right in horizontal
        if abs(x - start) <= 5 and abs(bottom - y) <= 10
        if 12 <= x < width // 2 and right < width - 12 and top >= 12 and y < height - 14
    }
    if not candidates:
        raise ImageRefusal("chart_plot_incomplete")
    first = min(candidates)
    if any(max(abs(a - b) for a, b in zip(first, candidate, strict=True)) > 5 for candidate in candidates):
        raise ImageRefusal("chart_plot_ambiguous")
    return Box(left=first[0], top=first[1], right=first[2] + 1, bottom=first[3] + 1)


def _centers(indices: list[int]) -> tuple[int, ...]:
    groups: list[list[int]] = []
    for index in indices:
        if groups and groups[-1][-1] + 1 == index:
            groups[-1].append(index)
        else:
            groups.append([index])
    return tuple(median_low(group) for group in groups)


def _tick_positions(ink: bytes, width: int, plot: Box, side: str) -> tuple[int, ...]:
    bottom = plot.bottom - 1
    if side == "x":
        return _centers([
            x for x in range(plot.left + 8, plot.right - 8)
            if ink[(bottom + 4) * width + x] and ink[(bottom + 5) * width + x]
        ])  # fmt: skip
    rail = plot.left if side == "left" else plot.right - 1
    direction = -1 if side == "left" else 1
    return _centers([
        y for y in range(plot.top, bottom)
        if all(ink[y * width + rail + direction * offset] for offset in (3, 4, 5))
    ])  # fmt: skip


def tick_windows(grey: bytes, width: int, height: int, plot: Box) -> tuple[Box, ...]:
    ink = grey.translate(_INK)
    columns = _tick_positions(ink, width, plot, "x")
    rows = _tick_positions(ink, width, plot, "left")
    if len(columns) > 32 or len(rows) > 32:
        raise ImageRefusal("chart_layout_ocr_output_limit")
    bottom = plot.bottom
    radius = min(((b - a) // 2 for a, b in pairwise(columns)), default=45)
    clip = min(((b - a) // 2 for a, b in pairwise(rows)), default=24)
    return (
        *(Box(left=max(0, x - radius), top=bottom + 7, right=min(width, x + radius),
              bottom=min(height, bottom + 36)) for x in columns if radius >= 12),
        *(Box(left=max(0, plot.left - 100), top=max(0, y - min(clip, 24)), right=plot.left - 10,
              bottom=min(height, y + min(clip, 24))) for y in rows if clip >= 12),
    )  # fmt: skip


def _ticks(
    words: tuple[Word, ...], positions: tuple[int, ...], *, horizontal: bool
) -> tuple[tuple[Tick, ...], set[Word]]:
    ticks, used = [], set()
    tolerance = 13 if horizontal else 9
    for at in positions:
        matches = [word for word in words if abs((word.x if horizontal else word.y) - at) <= tolerance]
        if len(matches) != 1 or matches[0] in used or matches[0].confidence < _MIN_CONFIDENCE:
            continue
        word = matches[0]
        value = word.text.replace("\u2212", "-")
        if (_LABEL if horizontal else _VALUE).fullmatch(value):
            ticks.append(Tick(at=at, text=value))
            used.add(word)
    return tuple(ticks), used


def _line(words: tuple[Word, ...]) -> str | None:
    if not words or any(word.confidence < _MIN_CONFIDENCE for word in words):
        return None
    if max(word.y for word in words) - min(word.y for word in words) > 7:
        return None
    ordered = sorted(words, key=lambda word: word.left)
    if any(b.left - a.right > max(18, a.bottom - a.top) for a, b in pairwise(ordered)):
        return None
    text = " ".join(word.text for word in ordered)
    return text if _LABEL.fullmatch(text) or _TITLE.fullmatch(text) else None


def _axis(name: str, words: tuple[Word, ...], ticks: tuple[Tick, ...], plot: Box) -> Axis:
    match = _TITLE.fullmatch(_line(words) or "")
    title, unit = match.groups() if match else (None, None)
    if unit:
        unit = {"bp": "bp", "bps": "bp", "%": "percent", "percent": "percent", "ratio": "ratio"}.get(
            unit.casefold(), unit.upper()
        )
    candidates: list[Scale] = []
    for mode in ("linear", "log"):
        candidate = Axis(id=name, title=title, unit=unit, scale=mode, ticks=ticks)
        try:
            _calibrate(candidate, plot)
        except ImageRefusal:
            continue
        candidates.append(candidate.scale)
    return Axis(
        id=name, title=title, unit=unit, scale=candidates[0] if len(candidates) == 1 else "unknown", ticks=ticks
    )


def _legend(source: Raster, words: tuple[Word, ...]) -> tuple[Legend | None, tuple[int, int, int] | None]:
    label = _line(words)
    if not label or source.channels < 3:
        return None, None
    x, y = min(word.left for word in words), min(word.top for word in words)
    bottom, right = max(word.bottom for word in words), max(word.right for word in words)
    swatch = Box(left=max(0, x - 38), top=max(0, y - 3), right=x, bottom=min(source.image.height, bottom + 3))
    colours: Counter[tuple[int, int, int]] = Counter()
    for j in range(swatch.top, swatch.bottom):
        start = (j * source.image.width + swatch.left) * source.channels
        end = start + (swatch.right - swatch.left) * source.channels
        for pos in range(start, end, source.channels):
            r, g, b = source.pixels[pos : pos + 3]
            if max(r, g, b) - min(r, g, b) >= 55:
                # Nearby colors belong to the same swatch after ordinary compression.
                colours[min(255, (r + 8) // 16 * 16), min(255, (g + 8) // 16 * 16), min(255, (b + 8) // 16 * 16)] += 1
    ranked = colours.most_common()
    if not ranked or ranked[0][1] < 12:
        return None, None
    primary, count = ranked[0]
    if any(n * 2 >= count and max(abs(a - b) for a, b in zip(primary, rgb, strict=True)) > 24 for rgb, n in ranked[1:]):
        return None, None
    box = Box(left=swatch.left, top=swatch.top, right=right, bottom=swatch.bottom)
    return Legend(series="series-0", label=label, axis="axis-0", swatch="observed-swatch", box=box), primary


def _marks(
    source: Raster, plot: Box, colour: tuple[int, int, int], ticks: tuple[Tick, ...]
) -> tuple[Form, tuple[Mark, ...], tuple[Candle, ...]]:
    observed: list[list[int]] = [[] for _ in range(plot.right - plot.left)]
    r, g, b = colour
    for y in range(plot.top, plot.bottom):
        offset = (y * source.image.width + plot.left) * source.channels
        for column, seen in enumerate(observed):
            pos = offset + column * source.channels
            red, green, blue = source.pixels[pos : pos + 3]
            if max(abs(r - red), abs(g - green), abs(b - blue)) <= 24:
                seen.append(y)
    sections = [observed[tick.at - plot.left] for tick in ticks]
    if len(sections) < 2 or any(not part or part[-1] - part[0] + 1 != len(part) for part in sections):
        return "unsupported", (), ()
    spans = [observed[a.at - plot.left : b.at - plot.left] for a, b in pairwise(ticks)]
    if all(len(part) <= 12 for part in sections) and all(sum(map(bool, span)) * 20 >= len(span) * 19 for span in spans):
        return "line", tuple(
            Mark(series="series-0", x=tick.at, y=median_low(part), error_pixels=max(3, len(part) // 2 + 2))
            for tick, part in zip(ticks, sections, strict=True)
        ), ()  # fmt: skip
    baseline = plot.bottom - 1
    isolated = all(not any(span[len(span) // 3 : len(span) * 2 // 3]) for span in spans)
    if not isolated:
        return "unsupported", (), ()
    if all(len(part) >= 8 and baseline - 3 <= part[-1] < baseline for part in sections):
        return "bar", tuple(
            Mark(series="series-0", x=tick.at, y=part[0], error_pixels=4)
            for tick, part in zip(ticks, sections, strict=True)
        ), ()  # fmt: skip
    candles = []
    for tick, stem in zip(ticks, sections, strict=True):
        center = tick.at - plot.left
        left, right = observed[center - 4], observed[center + 4]
        if (
            len(left) < 5
            or left != right
            or left[-1] - left[0] + 1 != len(left)
            or not (stem[0] + 3 <= left[0] < left[-1] <= stem[-1] - 3 < baseline - 6)
        ):
            return "unsupported", (), ()
        candles.append(Candle(series="series-0", x=tick.at, wick_top=stem[0], body_top=left[0],
                              body_bottom=left[-1], wick_bottom=stem[-1], error_pixels=4))  # fmt: skip
    # Wick extrema are visible. Color and body position alone cannot identify open or close.
    return "candlestick", (), tuple(candles)


def read_layout(source: Raster, grey: bytes, words: tuple[Word, ...], plot: Box | None) -> Layout:
    sha = source.image.sha256
    ink = grey.translate(_INK)
    width = source.image.width
    if plot is None:
        return Layout(image_sha256=sha, panels=(Panel(
            id="panel-0", form="unsupported", plot=None, x_axis=None, y_axes=(), legends=(), cropped=True,
        ),))  # fmt: skip

    x_positions = _tick_positions(ink, width, plot, "x")
    y_positions = _tick_positions(ink, width, plot, "left")
    if len(x_positions) > 32 or len(y_positions) > 32:
        raise ImageRefusal("chart_layout_ocr_output_limit")
    x_words = tuple(w for w in words if plot.left <= w.x < plot.right and plot.bottom + 7 <= w.top <= plot.bottom + 30)
    y_words = tuple(w for w in words if w.right < plot.left and plot.top - 10 <= w.y < plot.bottom)
    x_ticks, read_x = _ticks(x_words, x_positions, horizontal=True)
    y_ticks, read_y = _ticks(y_words, y_positions, horizontal=False)
    x_title_words = tuple(w for w in words if plot.left <= w.x < plot.right and w.top >= plot.bottom + 34)
    y_title_words = tuple(w for w in words if w.left <= plot.left + 12 and w.bottom <= plot.top - 5)
    right_ticks = _tick_positions(ink, width, plot, "right")
    right_words = tuple(w for w in words if plot.right + 4 <= w.left and plot.top - 10 <= w.y < plot.bottom)
    dual = len(right_ticks) >= 2 or sum(bool(_VALUE.fullmatch(w.text)) for w in right_words) >= 2
    legend_words = tuple(w for w in words if plot.left + 12 < w.left < plot.right and w.bottom <= plot.top - 5)
    title_x = _line(x_title_words)
    axis = _axis("axis-0", y_title_words, y_ticks, plot)
    legend, colour = _legend(source, legend_words)
    x_axis = Axis(id="x-axis", title=title_x, unit=None, scale="category", ticks=x_ticks)
    axes = (axis, Axis(id="axis-1", title=None, unit=None, scale="unknown", ticks=())) if dual else (axis,)
    allowed = read_x | read_y | set(x_title_words if title_x else ()) | set(y_title_words if axis.unit else ())
    if legend:
        allowed.update(legend_words)
    risks = len(set(words) - allowed)
    if _INSTRUCTIONS.search(" ".join(word.text for word in words)):
        risks = max(1, risks)
    complete = len(y_ticks) == len(y_positions) and len(x_ticks) == len(x_positions)
    form, marks, candles = (
        ("unsupported", (), ()) if dual or not complete or colour is None else _marks(source, plot, colour, x_ticks)
    )
    panel = Panel(id="panel-0", form=form, plot=plot, x_axis=x_axis, y_axes=axes,
                  legends=(legend,) if legend else (), marks=marks, candles=candles)  # fmt: skip
    return Layout(image_sha256=sha, panels=(panel,), unattributed_text=risks)
