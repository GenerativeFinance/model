"""Hypothetical shocks against fixed obligations, and what may be said about their weights.

The reference follows each unit of revenue from its bill to the month in which it is collected. The product adds up
months instead. It covers the stated scenarios only. Simulated paths are checked for repetition, not recalculated.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any

from ..canonical import EvalError, digest, identical, load, sha256_hex
from ..corporate.reference import nearest_even
from .harness import Json

PPM = 1_000_000
ROOT = Path(__file__).parents[4]


def book() -> Json:
    out: Json = load(ROOT / "cases" / "quant" / "forecast.v1.json")
    return out


def path(spec: Json, scenario: Json) -> Json:
    count = len(spec["periods"])
    ledger = [0] * count
    owed = billed = 0
    for month, base in enumerate(spec["receiptsMinor"]):
        bill = nearest_even(int(base) * (PPM + scenario["values"]["revenue_change"][month]), PPM)
        late = nearest_even(bill * scenario["values"]["late_share"][month], PPM)
        billed += bill
        for when, part in ((month, bill - late), (month + scenario["delayPeriods"], late)):
            if when < count:
                ledger[when] += part
            else:
                owed += part
    cash, closing, breach = int(spec["openingCashMinor"]), [], None
    for month, period in enumerate(spec["periods"]):
        cash += ledger[month] - sum(int(o["amountMinor"]) for o in spec["obligations"] if o["period"] == period)
        closing.append(str(cash))
        if breach is None and cash < int(spec["reserveMinor"]):
            breach = period
    return {
        "closing": closing,
        "collected": [str(x) for x in ledger],
        "billedMinor": str(billed),
        "owedAtEndMinor": str(owed),
        "firstReserveBreach": breach,
    }


def weighted(spec: Json, closings: dict[str, int]) -> Json:
    """Unknown stays unknown. Weights are neither completed nor rescaled."""
    weights = {s["id"]: s["probabilityPpm"] for s in spec["scenarios"]}
    if None in weights.values():
        return {"status": "withheld", "reason": "probability_missing"}
    total = sum(weights.values())
    if total != PPM:
        return {"status": "withheld", "reason": "probabilities_do_not_total_one", "totalPpm": total}
    mean = sum((Fraction(weights[name], PPM) * value for name, value in closings.items()), Fraction(0))
    return {"status": "computed", "closingMinor": str(nearest_even(mean.numerator, mean.denominator))}


def reference(spec: Json) -> Json:
    for s in spec["scenarios"]:
        weight = s["probabilityPpm"]
        values = [weight] if weight is not None else []
        shares = s["values"]["late_share"]
        if any(not 0 <= v <= PPM for v in [*values, *shares]) or min(s["values"]["revenue_change"]) < -PPM:
            return {"error": "INVALID_INTEGER"}
    paths = {s["id"]: path(spec, s) for s in spec["scenarios"]}
    return {
        "paths": paths,
        "weighted": weighted(spec, {name: int(p["closing"][-1]) for name, p in paths.items()}),
        "obligations": digest(spec["obligations"]),
    }


def changed(spec: Json, changes: list[Any]) -> Json:
    out = deepcopy(spec)
    for where, value in changes:
        *way, last = where.split(".")
        place: Any = out
        for step in way:
            place = place[int(step) if isinstance(place, list) else step]
        place[last] = value
    return out


_PROBE = """
import json, sys
sys.path[:0] = sys.argv[1:3]
import scenario_set
out = []
for spec in json.load(sys.stdin):
    try:
        out.append({"value": scenario_set.run(spec)})
    except Exception as error:
        out.append({"error": getattr(error, "code", None) or "CRASH:" + type(error).__name__})
json.dump(out, sys.stdout)
"""


def product(checkout: Path, specs: list[Json]) -> list[Json]:
    """`scenario_set.py` read in place, without bytecode. Its answers in the shape of the reference."""
    folders = [str(checkout / "platform/evaluation"), str(checkout / "platform/services/quant-engine")]
    done = subprocess.run(  # noqa: S603 - fixed interpreter and program, no shell
        [sys.executable, "-B", "-S", "-c", _PROBE, *folders],
        input=json.dumps(specs),
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
    )
    if done.returncode:
        raise EvalError("kernel_unavailable", done.stderr.strip()[-300:])
    out = []
    for answer in json.loads(done.stdout):
        if "error" in answer:
            out.append(answer)
            continue
        value = answer["value"]
        paths = {
            s["id"]: {
                "closing": [p["closingMinor"] for p in s["path"]["periods"]],
                "collected": [p["collectedMinor"] for p in s["path"]["periods"]],
                **{k: s["path"][k] for k in ("billedMinor", "owedAtEndMinor", "firstReserveBreach")},
            }
            for s in value["scenarios"]
            if "path" in s
        }
        simulated = {s["id"]: digest(s["closingsMinor"]) for s in value["scenarios"] if "closingsMinor" in s}
        out.append(
            {
                "paths": paths,
                "weighted": value["weightedClosing"],
                "obligations": value["obligationsSha256"],
                "simulated": simulated,
            }
        )
    return out


def run(checkout: Path | None = None) -> Json:
    held = book()
    specs = [changed(held["scenario_spec"], c["changes"]) for c in held["scenario_cases"]]
    second = [reference(s) for s in specs]
    judged = product(checkout, specs) if checkout else second
    rows = []
    for case, spec, answer, own in zip(held["scenario_cases"], specs, judged, second, strict=True):
        want, bad = case["expected"], []
        if want["error"]:
            bad += [] if answer.get("error") == own.get("error") == want["error"] else ["error"]
        elif "error" in answer:
            bad.append(f"refused:{answer['error']}")
        else:
            bad += [f"hand:{n}" for n, p in want["paths"].items() if not identical(answer["paths"][n], p)]
            bad += [] if identical(answer["weighted"], want["weighted"]) else ["hand:weighted"]
            bad += [f"reference:{k}" for k in ("paths", "weighted") if not identical(answer[k], own[k])]
            bad += [] if answer["obligations"] == digest(spec["obligations"]) else ["obligations_moved"]
        rows.append({"case_id": case["case_id"], "problems": bad})
    source = checkout / "platform/evaluation/scenario_set.py" if checkout else None
    return {
        "schema": "gefi.model.scenario-run.v1",
        "judged": "product" if checkout else "independent_reference",
        "source_sha256": sha256_hex(source.read_bytes()) if source else None,
        "rows": rows,
        "hypothetical": True,
        "evidence_class": "synthetic_benchmark",
        "state": "failed" if any(r["problems"] for r in rows) else "passed",
    }
