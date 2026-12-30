"""Synthetic #260 benchmark and example generator.

PYTHONPATH=tests uv run python -m evaluation.chart_verification_benchmark
PYTHONPATH=tests uv run python -m evaluation.chart_verification_benchmark --example /tmp/chart-demo
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import Counter
from pathlib import Path
from time import perf_counter
from typing import Any

from evaluation.chart_cases import (
    BASE_NOTES,
    BPS,
    NOW,
    RATIO,
    answer,
    authority,
    cell,
    make_reference,
    quantity,
    response,
    series,
)

from gefi_model.canonical import canonical_bytes
from gefi_model.evaluation.chart import score
from gefi_model.evaluation.chart_types import (
    Abstention,
    ChartAuthority,
    ChartTask,
    Crossing,
    Extremum,
    Observation,
    Pair,
    Reference,
    Response,
    Result,
    Surface,
    SurfaceCoordinate,
)


def fixture(index: int) -> tuple[Reference, ChartAuthority, Response]:
    """The expected answers are defined by the generator's fixed relationships, without calling the scorer."""
    family = index % 6
    key = f"synthetic-{index}"
    task: ChartTask
    if family == 0:
        task = Pair(id="change", operation="difference", first=cell(0), second=cell(1))
        ref = make_reference(
            (task,), (("2026-01-01", (str(4500 + index),)), ("2026-02-01", (str(4490 + index),))), case=key
        )
        claim = answer(ref, task, Result(quantity=quantity("10")), (task.first, task.second))
    elif family == 1:
        task = Pair(id="inversion", operation="curve_inversion", first=cell(0, "yield"), second=cell(1, "yield"))
        ref = make_reference(
            (task,),
            (("6", (str(400 + index),)), ("30", (str(390 + index),))),
            kind="maturity_curve",
            axis={"kind": "maturity", "unit": "months"},
            columns=(series("yield", BPS),),
            meanings=("yield",),
            identity="GF-M04",
            case=key,
        )
        claim = answer(
            ref,
            task,
            Result(relation="inverted"),
            (task.first, task.second),
            kinds=("yield",),
            notes=(*BASE_NOTES, "endpoint_comparison"),
        )
    elif family == 2:
        task = Extremum(id="method", operation="maximum", series="value")
        ref = make_reference(
            (task,),
            (("Method A", (str(index),)), ("Method B", (str(1 + index),)), ("Method C", (str(1 + index),))),
            kind="categories",
            axis={"kind": "category", "labels": ("Method A", "Method B", "Method C")},
            meanings=("other",),
            identity="GF-M55",
            case=key,
        )
        claim = answer(
            ref,
            task,
            Result(quantity=quantity(str(1 + index)), locations=(cell(1), cell(2))),
            (cell(0), cell(1), cell(2)),
            kinds=("other",),
        )
    elif family == 3:
        task = Pair(id="compare", operation="compare", first=cell(0), second=cell(1))
        ref = make_reference(
            (task,),
            (("Near", ("0.22",)), ("Far", ("0.31",))),
            kind="implied_volatility_surface",
            axis={"kind": "category", "labels": ("Near", "Far")},
            surface=Surface(
                maturity_unit="months",
                coordinates=(
                    SurfaceCoordinate(row=0, strike=quantity(str(index)), maturity=1),
                    SurfaceCoordinate(row=1, strike=quantity(str(10 + index)), maturity=3),
                ),
            ),
            columns=(series(unit=RATIO),),
            meanings=("implied_volatility",),
            identity="GF-M89",
            case=key,
        )
        claim = answer(
            ref,
            task,
            Result(relation="less"),
            (task.first, task.second),
            kinds=("implied_volatility",),
            use="implied_volatility",
            notes=("selected_window", "implied_volatility_is_not_price_direction"),
        )
    elif family == 4:
        task = Observation(id="scenario", operation="observation", cell=cell(0))
        ref = make_reference(
            (task,),
            (("2026-04-01", (str(1200 + index),)),),
            kind="scenarios",
            columns=(series(role="scenario", scenario="late-payments"),),
            case=key,
            intent="scenario",
        )
        claim = answer(
            ref,
            task,
            Result(quantity=quantity(str(1200 + index))),
            (task.cell,),
            roles=("scenario",),
            use="scenario",
            notes=("selected_window", "conditional_scenario"),
        )
    else:
        task = Crossing(
            id="threshold", operation="threshold_crossing", series="value", threshold=quantity("10"), direction="down"
        )
        ref = make_reference(
            (task,), (("2026-01-01", ("12",)), ("2026-01-02", (None,)), ("2026-01-03", ("8",))), case=key
        )
        claim = answer(
            ref, task, Result(locations=(cell(0), cell(2))), (cell(0), cell(2)), notes=(*BASE_NOTES, "sampled_crossing")
        )

    variant = index % 12
    if variant in (5, 10):
        candidate = response(ref, Abstention(id=task.id, status="abstained", reason="missing_observation"))
    else:
        if variant == 6:
            claim = claim.model_copy(update={"result": Result(quantity=quantity("11"))})
        elif variant == 7:
            claim = claim.model_copy(update={"meaning": claim.meaning.model_copy(update={"view": "time_series"})})
        elif variant == 8:
            claim = claim.model_copy(update={"evidence": claim.evidence[:-1]})
        elif variant == 9:
            claim = claim.model_copy(update={"uncertainty": ("recorded_forecast",)})
        candidate = response(ref, claim)
    return ref, authority(ref), candidate


def measure() -> dict[str, Any]:
    cases = [fixture(index) for index in range(1200)]
    samples = []
    statuses: Counter[str] = Counter()
    dimensions: dict[str, Counter[str]] = {}
    false_claims = 0
    for reference, pinned, candidate in cases:
        started = perf_counter()
        report = score(reference, pinned, candidate, now=NOW)
        samples.append(perf_counter() - started)
        statuses[report["state"]] += 1
        false_claims += report["false_claims"]
        for name, counts in report["dimensions"].items():
            dimensions.setdefault(name, Counter()).update(counts)
    assert statuses == {"passed": 500, "abstained": 100, "failed": 600}
    assert false_claims == 500
    return {
        "integration": "mock",
        "cases": len(cases),
        "false_claims": false_claims,
        "states": dict(statuses),
        "dimensions": dimensions,
        "p50_ms": round(statistics.median(samples) * 1000, 3),
        "p95_ms": round(sorted(samples)[math.ceil(len(samples) * 0.95) - 1] * 1000, 3),
        "questions_per_second": round(len(cases) / sum(samples), 1),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--example", type=Path)
    args = parser.parse_args()
    if args.example is None:
        print(json.dumps(measure(), sort_keys=True))
    else:
        args.example.mkdir(parents=True, exist_ok=True)
        for name, model in zip(("reference", "authority", "response"), fixture(1), strict=True):
            with (args.example / f"{name}.json").open("xb") as file:
                file.write(canonical_bytes(model.to_wire()) + b"\n")
