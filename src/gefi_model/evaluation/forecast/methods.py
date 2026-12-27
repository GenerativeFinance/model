"""Naive baselines, an independent bridge regression, and the adapter for the product's GF-M01 nowcast.

A forecaster takes a list of requests and gives one answer for each: `{estimate, lower, upper}` as decimal text, or
`{unavailable: code}`. A request names the origin, so a forecaster may be handed rows of the future on purpose.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction
from math import ceil
from pathlib import Path
from typing import Any

from ..canonical import EvalError, digest, sha256_hex
from .data import INDICATOR, TARGET, as_of, months, quarter, quarter_index

Request = dict[str, Any]
Answer = dict[str, Any]
Forecaster = Callable[[list[Request]], list[Answer]]
_WIDE = Context(prec=80, rounding=ROUND_HALF_EVEN)


def text(value: Fraction, places: int = 12) -> str:
    """Decimal text, half to even, without trailing zeros."""
    units = value * 10**places
    whole = units.numerator // units.denominator
    rest = units - whole
    whole += rest > Fraction(1, 2) or (rest == Fraction(1, 2) and whole % 2)
    shown = format(Decimal(whole).scaleb(-places, context=_WIDE), "f")
    shown = shown.rstrip("0").rstrip(".") if "." in shown else shown
    return "0" if shown in ("-0", "") else shown


def each(method: Callable[[Request], Answer]) -> Forecaster:
    def many(requests: list[Request]) -> list[Answer]:
        out = []
        for request in requests:
            try:
                out.append(method(request))
            except EvalError as error:
                out.append({"unavailable": error.code})
        return out

    return many


def _mean(values: list[Fraction]) -> Fraction:
    return sum(values, Fraction(0)) / len(values)


def _known(request: Request) -> dict[str, Fraction]:
    facts = as_of(request["rows"], request["origin"])
    return {p: Fraction(v) for (s, p), v in facts.items() if s == TARGET and v is not None}


def _point(value: Fraction | None, why: str) -> Answer:
    if value is None:
        return {"unavailable": why}
    return {"estimate": text(value), "lower": None, "upper": None}


@each
def last_value(request: Request) -> Answer:
    """The newest target known at the origin, for a period before the one that is asked."""
    past = {p: v for p, v in _known(request).items() if p < request["target_period"]}
    return _point(past[max(past)] if past else None, "no_earlier_target")


@each
def same_quarter_last_year(request: Request) -> Answer:
    wanted = quarter(quarter_index(request["target_period"]) - 4)
    return _point(_known(request).get(wanted), "no_target_a_year_ago")


def _trained(request: Request) -> list[Fraction]:
    """Targets of the training periods that were public, oldest first. A period without a value stays out."""
    known = _known(request)
    return [known[p] for p in sorted(request["training"]) if p in known]


@each
def training_mean(request: Request) -> Answer:
    """The level and nothing else. Hard to beat where the target is noise."""
    past = _trained(request)
    return _point(_mean(past) if past else None, "no_earlier_target")


@each
def drift(request: Request) -> Answer:
    """The straight line from the first to the last known target, drawn on to the period that is asked."""
    known = _known(request)
    past = [p for p in sorted(request["training"]) if p in known]
    if len(past) < 2:
        return {"unavailable": "no_earlier_target"}
    a, b, c = (quarter_index(p) for p in (past[0], past[-1], request["target_period"]))
    first, last = known[past[0]], known[past[-1]]
    return _point(last + (last - first) * Fraction(c - b, b - a), "")


BASELINES: dict[str, Forecaster] = {
    "last_value": last_value,
    "same_quarter_last_year": same_quarter_last_year,
    "training_mean": training_mean,
    "drift": drift,
}


@each
def bridge(request: Request) -> Answer:
    """Least squares of the target on the quarter's mean indicator, in exact fractions. Written from the published
    description of GF-M01, not from its code, so it can check that model as well as stand in for it."""
    facts = as_of(request["rows"], request["origin"])

    def mean(period: str, whole: bool) -> Fraction | None:
        found = [facts.get((INDICATOR, m)) for m in months(period)]
        values = [Fraction(v) for v in found if v is not None]
        return _mean(values) if values and (len(values) == 3 or not whole) else None

    pairs = []
    for period in request["training"]:
        y, x = facts.get((TARGET, period)), mean(period, True)
        if y is not None and x is not None:
            pairs.append((x, Fraction(y)))
    if len(pairs) < 3:
        return {"unavailable": "insufficient_training"}
    n = len(pairs)
    mx, my = _mean([x for x, _ in pairs]), _mean([y for _, y in pairs])
    spread = sum(((x - mx) * (x - mx) for x, _ in pairs), Fraction(0))
    if spread == 0:
        return {"unavailable": "singular"}
    slope = sum(((x - mx) * (y - my) for x, y in pairs), Fraction(0)) / spread
    base = my - slope * mx
    now = mean(request["target_period"], False)
    if now is None:
        return {"unavailable": "no_indicator_for_the_period"}
    estimate = base + slope * now
    gaps = sorted(abs(y - base - slope * x) for x, y in pairs)
    rank = ceil(Fraction(request["level"]) * (n + 1))
    if rank > n:
        return {"estimate": text(estimate), "lower": None, "upper": None}
    return {
        "estimate": text(estimate),
        "lower": text(estimate - gaps[rank - 1]),
        "upper": text(estimate + gaps[rank - 1]),
    }


# ---------------------------------------------------------------- the product

FOLDER = "platform/services/quant-engine/gefi_quant"
FILES = ("__init__", "cash", "reference_common", "forecast_common", "macro_nowcast")
_PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
from gefi_quant.macro_nowcast import nowcast
out = []
for request in json.load(sys.stdin):
    try:
        out.append(nowcast(request))
    except Exception as error:
        out.append({"errorCode": getattr(error, "code", None) or "CRASH:" + type(error).__name__})
json.dump(out, sys.stdout)
"""
_UNAVAILABLE = {
    "INSUFFICIENT_TRAINING": "insufficient_training",
    "NO_TARGET_QUARTER_INDICATOR_DATA": "no_indicator_for_the_period",
    "SINGULAR_DESIGN": "singular",
    "VINTAGE_ORDER": "ambiguous_vintage",
}


class ProductNowcast:
    """GF-M01 `macro-nowcast-1.0.0`, copied from a read-only checkout and run in its own process."""

    def __init__(self, product: Path, edit: tuple[str, str] | None = None) -> None:
        self._home = tempfile.TemporaryDirectory(prefix="gefi-nowcast-")
        folder = Path(self._home.name) / "gefi_quant"
        folder.mkdir()
        self.files = {}
        for name in FILES:
            source = (product / FOLDER / f"{name}.py").read_text(encoding="utf-8")
            if edit and name == "macro_nowcast":
                if source.count(edit[0]) != 1:
                    raise EvalError("mutation_does_not_apply", edit[0])
                source = source.replace(*edit)
            (folder / f"{name}.py").write_text(source, encoding="utf-8")
            self.files[name] = sha256_hex(source.encode())
        self.digest = digest(self.files)

    def close(self) -> None:
        self._home.cleanup()

    def __call__(self, requests: list[Request]) -> list[Answer]:
        wire = [
            {
                "target": {
                    "id": TARGET,
                    "kind": "gdp_growth",
                    "geography": "SYN",
                    "transform": "qoq",
                    "annualisationFactor": 1,
                    "compounding": "none",
                    "unit": "percent",
                },
                "indicators": [{"id": INDICATOR, "geography": "SYN", "frequency": "monthly", "transform": "level"}],
                "releases": [
                    {
                        "seriesId": r["series"],
                        "geography": "SYN",
                        "period": r["period"],
                        "value": r["value"],
                        "publishedAt": r["published_at"],
                        "vintage": r["vintage"],
                    }
                    for r in q["rows"]
                    if r["value"] is not None  # GF-M01 has no form for an empty release
                ],
                "origin": q["origin"],
                "previousOrigin": None,
                "targetPeriod": q["target_period"],
                "trainingPeriods": q["training"],
                "intervalLevel": q["level"],
                "requestedAssurance": "none",
            }
            for q in requests
        ]
        done = subprocess.run(  # noqa: S603 - fixed interpreter and program, no shell
            [sys.executable, "-B", "-S", "-c", _PROBE, self._home.name],
            input=json.dumps(wire),
            capture_output=True,
            text=True,
            timeout=100,
            env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
        )
        if done.returncode:
            raise EvalError("kernel_unavailable", done.stderr.strip()[-300:])
        return [self._answer(found) for found in json.loads(done.stdout)]

    @staticmethod
    def _answer(found: dict[str, Any]) -> Answer:
        code = found.get("errorCode") or found.get("unavailableReason")
        if code:
            return {"unavailable": _UNAVAILABLE.get(code, f"product:{code}")}
        interval = found["interval"] or {"lower": None, "upper": None}
        shown = {"estimate": found["estimate"], "lower": interval["lower"], "upper": interval["upper"]}
        # One spelling for one number: the product writes trailing zeros.
        return {name: None if value is None else text(Fraction(value)) for name, value in shown.items()}
