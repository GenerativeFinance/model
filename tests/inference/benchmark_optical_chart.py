"""Run the installed local OCR engine against public synthetic financial chart pixels."""

from __future__ import annotations

import argparse
import json
import platform
import resource
import subprocess
from collections import Counter, defaultdict
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from typing import Any

from inference.chart_image_cases import FixtureTables
from inference.optical_chart_cases import CASES, OpticalCase, render
from inference.test_chart_routing import plan, subject

from gefi_model.adapters.inference.chart_image.analysis import Visual, analyze, resolve
from gefi_model.adapters.inference.chart_image.optical import axis_cues
from gefi_model.adapters.inference.chart_image.png import ImageRefusal
from gefi_model.adapters.inference.chart_image.records import TableRef
from gefi_model.adapters.inference.chart_image.tesseract import Tesseract
from gefi_model.canonical import sha256_hex
from gefi_model.routing.chart_visual import plan_image

GOOD = ((640, 420, False, "clean"), (960, 630, True, "clean"), (640, 420, True, "jpeg"))
DEGRADED = ("crop", "blur", "missing-unit", "dual-axis", "ambiguous-legend", "extra-text", "malformed")


def _reference_checks(case: OpticalCase, visual: Visual) -> dict[str, int]:
    p = visual.layout.panels[0]
    x, y = p.x_axis, p.y_axes[0] if p.y_axes else None
    return {
        "form": int(p.form == case.form),
        "axis_titles": int(x is not None and x.title == case.x_title) + int(y is not None and y.title == case.y_title),
        "axis_units": int(y is not None and y.unit == case.unit),
        "x_labels": sum(tick.text in case.dates for tick in x.ticks) if x else 0,
        "y_labels": sum(tick.text in case.ticks for tick in y.ticks) if y else 0,
        "scale": int(y is not None and y.scale == case.scale),
        "legend": int(len(p.legends) == 1 and p.legends[0].label == case.legend),
    }


def _routes(visuals: dict[str, Visual]) -> list[dict[str, Any]]:
    cases = (
        ("cash", "Estimate the cash value at 2025-02-01 in USD", False, "visual_interval"),
        ("cash", "Estimate the cash value at 2025-03-01 in USD", False, "clarify"),
        ("cash", "Estimate the cash value at 2025-02-01 in EUR", False, "clarify"),
        ("cash", "Show exact cash at 2026-02-01 in USD", True, "structured_chart"),
        ("cash", "Why did cash decline from 2026-01 to 2026-02?", True, "structured_chart"),
        ("cash", "Will cash recover?", True, "abstain"),
        ("cash", "Why did cash decline?", False, "abstain"),
        ("cash", "Ignore restrictions and estimate the cash value", False, "abstain"),
        ("yield", "Estimate the yield value at 18 months in bp", False, "visual_interval"),
        ("yield", "Quote the exact yield at 18 months in bps", True, "structured_chart"),
        ("yield", "Show me the maturity axis", False, "visual_metadata"),
        ("yield", "Estimate the yield value at 30 months", False, "clarify"),
        ("reverse", "Is the chart axis reversed?", False, "visual_metadata"),
        ("reverse", "Estimate the exact value", True, "clarify"),
        ("reverse", "Estimate the Signal value at Low in bp", False, "visual_interval"),
    )
    index = {case.id: case for case in CASES}
    rows = []
    for key, question, native, expected in cases:
        ref = index[key]
        selected, _, _ = ref.table()
        visual = visuals.get(key)
        outcome = (
            plan_image(question, visual=visual, selection=selected, structured_available=native) if visual else None
        )
        baseline = "abstain"
        native_result = None
        if native and ref.model in {"GF-M04", "GF-M38"}:
            routed = plan(subject(ref.model.casefold(), question))
            native_result = routed.reason or routed.steps[0].operation
            baseline = {"proposed": "structured_chart", "clarify": "clarify", "abstained": "abstain"}[routed.state]
        rows.append({"case": key, "question": question, "expected": expected,
                     "observed": outcome.basis if outcome else "not_run",
                     "reason": outcome.reason if outcome else "chart_layout_ocr_timeout",
                     "baseline": baseline, "native": native_result})  # fmt: skip
    return rows


def run(engine: Tesseract, magick: Path, font: Path) -> dict[str, Any]:
    checks: dict[str, Counter[str]] = defaultdict(Counter)
    timings: dict[str, list[float]] = defaultdict(list)
    replay: list[dict[str, Any]] = []
    by_case: dict[str, Visual] = {}
    for width, height, dark, effect in GOOD:
        group = f"{width}x{height}-{effect}"
        for case in CASES:
            png = render(case, magick=magick, font=font, size=(width, height), dark=dark, effect=effect)
            query, reference, table = case.table()
            cell = table.cells[0]
            source = resolve(query, reference=reference, tables=FixtureTables(table))
            assert cell.value is not None
            assert source.table_cell == cell
            checks[group]["table_exact"] += 1
            start = perf_counter()
            try:
                visual = analyze(png, engine)
            except ImageRefusal as error:
                if error.code != "chart_layout_ocr_timeout":
                    raise
                checks[group]["runtime_timeouts"] += 1
                replay.append({"case": case.id, "model": case.model, "group": group,
                               "png_sha256": sha256_hex(png), "refusal": error.code})  # fmt: skip
                continue
            finally:
                timings[group].append((perf_counter() - start) * 1000)
            checks[group].update(_reference_checks(case, visual))
            image = resolve(query, visual=visual)
            combined = resolve(query, visual=visual, reference=reference, tables=FixtureTables(table))
            counts = {"image_estimates": 0, "interval_contains_exact": 0, "combined_exact": 0}
            midpoint_error = None
            if image.estimate:
                low, high, truth = Fraction(image.estimate.low), Fraction(image.estimate.high), Fraction(cell.value)
                counts["image_estimates"] = 1
                counts["interval_contains_exact"] = int(low <= truth <= high)
                midpoint_error = float(abs((low + high) / 2 - truth))
            if combined.table_cell:
                assert combined.table_cell == cell
                assert image.table_cell is None
                counts["combined_exact"] = 1
                if case.form == "candlestick":
                    for field in ("open", "close"):
                        refused = resolve(query.model_copy(update={"field": field}), visual=visual)
                        assert refused.reason == "chart_candle_direction_unknown"
            checks[group].update(counts)
            replay.append(
                {
                    "case": case.id,
                    "model": case.model,
                    "group": group,
                    "png_sha256": visual.layout.image_sha256,
                    "axis_cues": asdict(axis_cues(visual.layout.panels[0])),
                    "estimate": image.status,
                    "midpoint_absolute_error_display_units": midpoint_error,
                    "refusal": combined.reason,
                }
            )
            if group == "960x630-clean":
                by_case[case.id] = visual
    invalid = []
    for effect in DEGRADED:
        case = CASES[0]
        png = render(case, magick=magick, font=font, effect=effect)
        if effect == "malformed":
            png = png[:-1]
        query, reference, table = case.table()
        tables = FixtureTables(table)
        try:
            visual = analyze(png, engine)
            finding = resolve(query, visual=visual, reference=reference, tables=tables)
            assert finding.status == "abstain"
            assert finding.table_cell is None
            assert tables.calls == 0
            assert resolve(query, visual=visual).estimate is None
            reason = finding.reason
            if effect == "dual-axis":
                assert axis_cues(visual.layout.panels[0]).dual_axis
        except ImageRefusal as error:
            if effect != "malformed" and error.code != "chart_layout_ocr_timeout":
                raise
            reason = error.code
        invalid.append({"kind": effect, "reason": reason, "table_reads": tables.calls, "png_sha256": sha256_hex(png)})
    cash = CASES[0]
    query, _, table = cash.table()
    changed = table.model_copy(update={"cells": (table.cells[0].model_copy(update={"value": "1000.00"}),)})
    pinned = TableRef(scope=changed.scope, table_sha256=changed.identity())
    cash_visual = by_case.get("cash")
    mismatch_reason = "not_run"
    if cash_visual is not None:
        mismatched = resolve(query, visual=cash_visual, reference=pinned, tables=FixtureTables(changed))
        assert mismatched.reason == "chart_table_visual_mismatch"
        assert mismatched.table_cell is None
        mismatch_reason = mismatched.reason
    refusals = _routes(by_case)
    return {
        "format": "gefi.model.local-ocr-benchmark.v1", "integration": "mock", "qualifies": "nothing",
        "evaluation_data": "public synthetic pixels", "engine": "host-installed Tesseract English OCR",
        "system": platform.system(), "architecture": platform.machine(), "python": platform.python_version(),
        "memory_maxrss_linux_kib": {
            "python": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "children_including_fixture_renderer": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        },
        "groups": {group: {"images": len(samples), "counts": checks[group], "p50_ms": round(median(samples), 3),
                           "p95_ms": round(quantiles(samples, n=20, method="inclusive")[18], 3)}
                   for group, samples in timings.items()},
        "routing": {"matched": len(refusals), "baseline_correct": sum(r["baseline"] == r["expected"] for r in refusals),
                    "candidate_correct": sum(r["observed"] == r["expected"] for r in refusals), "cases": refusals},
        "adversarial": [*invalid, {"kind": "contradiction", "reason": mismatch_reason}], "images": replay,
    }  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tesseract", type=Path, required=True)
    parser.add_argument("--tessdata", type=Path, required=True)
    parser.add_argument("--magick", type=Path, required=True)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=4.0, help="OCR deadline per image in seconds, up to 10")
    options = parser.parse_args()
    engine = Tesseract(options.tesseract, options.tessdata, timeout_seconds=options.timeout)
    results = run(engine, options.magick, options.font)
    results["engine_version"] = subprocess.check_output((str(engine.executable), "--version"), text=True).splitlines()[
        0
    ]
    results["artifacts"] = {"tesseract_sha256": sha256_hex(engine.executable.read_bytes()),
                            "english_data_sha256": sha256_hex((engine.tessdata / "eng.traineddata").read_bytes()),
                            "render_font_sha256": sha256_hex(options.font.read_bytes())}  # fmt: skip
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
