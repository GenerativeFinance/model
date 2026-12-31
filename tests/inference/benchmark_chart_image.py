"""Measure the held-out synthetic families through the three evidence paths."""

from __future__ import annotations

import json
import tracemalloc
from fractions import Fraction
from statistics import median
from time import perf_counter_ns
from typing import Any

from inference.chart_image_cases import FAMILIES, Fixture, FixtureOCR, FixtureTables, render

from gefi_model.adapters.inference.chart_image.analysis import analyze, resolve


def _measure(size: tuple[int, int]) -> dict[str, Any]:
    fixtures: list[Fixture] = []
    for family in FAMILIES:
        if family.split == "held_out":
            fixtures.extend(
                render(family, *size, alternate=alt, cropped=crop)
                for alt, crop in ((False, False), (True, False), (True, True))
            )
    image_times, table_times, combined_times = [], [], []
    expected_axes = expected_legends = axes = legends = estimated = contained = verified = denied = total = 0
    absolute_error = Fraction()
    tracemalloc.start()
    for fixture in fixtures:
        start = perf_counter_ns()
        visual = analyze(fixture.image, FixtureOCR(fixture.layout))
        image_times.append(perf_counter_ns() - start)
        if not any(panel.cropped for panel in fixture.layout.panels):
            expected_axes += (3 if fixture.family.dual else 2) * (2 if fixture.family.multipanel else 1)
            expected_legends += (2 if fixture.family.dual else 1) * (2 if fixture.family.multipanel else 1)
            for panel in visual.layout.panels:
                axes += panel.x_axis is not None and panel.x_axis.title == "Date"
                for axis in panel.y_axes:
                    correct_scale = "log" if fixture.family.logarithmic else "linear"
                    expected_title = "Value" if axis.id == "axis-0" else "Spread"
                    axes += axis.scale == correct_scale and axis.title == expected_title
                legends += sum(
                    (legend.series, legend.label, legend.axis)
                    in {("series-0", "A", "axis-0"), ("series-1", "B", "axis-1")}
                    for legend in panel.legends
                )
        table = FixtureTables(fixture.table)
        for query in fixture.queries:
            total += 1
            start = perf_counter_ns()
            exact = resolve(query, reference=fixture.ref, tables=table)
            table_times.append(perf_counter_ns() - start)
            pixel = resolve(query, visual=visual)
            start = perf_counter_ns()
            combined = resolve(query, visual=visual, reference=fixture.ref, tables=table)
            combined_times.append(perf_counter_ns() - start)
            assert exact.table_cell is not None
            assert exact.table_cell.value is not None
            expected = Fraction(exact.table_cell.value)
            if fixture.layout.panels[0].cropped:
                denied += combined.status == "abstain" and pixel.status == "abstain"
            else:
                verified += combined.table_cell == exact.table_cell
                if pixel.estimate is not None:
                    estimated += 1
                    low, high = Fraction(pixel.estimate.low), Fraction(pixel.estimate.high)
                    contained += low <= expected <= high
                    absolute_error += abs((low + high) / 2 - expected) / expected
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "size": list(size),
        "images": len(fixtures),
        "queries": total,
        "decoded_layout_median_ms": round(median(image_times) / 1e6, 3),
        "table_only_median_ms": round(median(table_times) / 1e6, 3),
        "combined_existing_layout_median_ms": round(median(combined_times) / 1e6, 3),
        "peak_traced_mib": round(peak / 1024**2, 3),
        "axis_metadata_correct": [axes, expected_axes],
        "legend_binding_correct": [legends, expected_legends],
        "pixel_coverage": [contained, estimated],
        "mean_midpoint_relative_error_bps": round(10_000 * float(absolute_error / estimated), 3),
        "combined_verified_table_cells": verified,
        "cropped_paths_refused": denied,
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "integration": "mock",
                "qualifies": "nothing",
                "runs": [_measure(size) for size in ((320, 240), (640, 360), (1280, 720))],
            },
            indent=2,
        )
    )
