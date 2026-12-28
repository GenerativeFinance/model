"""How a cash path answers to one shock at a time, to both together, and at which shock the reserve is lost.

The figures are hypothetical. They say what follows from an assumption, and never how likely it is.
"""

from __future__ import annotations

import itertools
from copy import deepcopy
from pathlib import Path
from typing import Any

from ..canonical import EvalError, digest
from .scenarios import PPM, book, product, reference

Json = dict[str, Any]
CUTS = (0, 100_000, 250_000, 500_000, 1_000_000)
LATE = (0, 250_000, 500_000, 1_000_000)
DELAYS = (1, 2)


def shocked(spec: Json, *, cut: int, late: int, delay: int) -> Json:
    """The first scenario of the book with one uniform shock. Obligations, cash and reserve stay as they are."""
    months = len(spec["periods"])
    scenario = deepcopy(spec["scenarios"][0])
    scenario |= {"id": "shock", "probabilityPpm": None, "delayPeriods": delay}
    scenario["values"] = {"revenue_change": [-cut] * months, "late_share": [late] * months}
    return {**deepcopy(spec), "scenarios": [scenario]}


def _paths(specs: list[Json], checkout: Path | None) -> list[Json]:
    answers = product(checkout, specs) if checkout else [reference(s) for s in specs]
    bad = [a["error"] for a in answers if "error" in a]
    if bad:
        raise EvalError("stress_refused", bad[0])
    return [a["paths"]["shock"] for a in answers]


def _breaks_reserve(path: Json) -> bool:
    return path["firstReserveBreach"] is not None


def break_even(spec: Json, *, late: int, delay: int) -> Json:
    """The smallest cut of revenue, in millionths, with which the reserve is lost in some month.

    A deeper cut never raises a bill, and never raises what is paid on time or late from it. So no month ends better,
    and the search may halve the range. The answer is shown with its neighbour, so nobody has to trust the search.
    """

    def broken(cut: int) -> bool:
        return _breaks_reserve(reference(shocked(spec, cut=cut, late=late, delay=delay))["paths"]["shock"])

    if broken(0):
        return {"late": late, "delay": delay, "status": "lost_without_a_cut", "cutPpm": None}
    if not broken(PPM):
        return {"late": late, "delay": delay, "status": "never_lost", "cutPpm": None}
    low, high = 0, PPM
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (low, middle) if broken(middle) else (middle, high)
    return {"late": late, "delay": delay, "status": "found", "cutPpm": high}


def run(checkout: Path | None = None, spec: Json | None = None) -> Json:
    base = spec or book()["scenario_spec"]
    grid = [{"cut": cut, "late": late, "delay": delay} for delay, late, cut in itertools.product(DELAYS, LATE, CUTS)]
    specs = [shocked(base, **shock) for shock in grid]
    judged, own = _paths(specs, checkout), _paths(specs, None)
    calm = own[0]
    rows, problems = [], []
    for shock, path, second in zip(grid, judged, own, strict=True):
        name = "cut={cut} late={late} delay={delay}".format(**shock)
        if path != second:
            problems.append(f"differs_from_reference:{name}")
        if int(path["billedMinor"]) != sum(map(int, path["collected"])) + int(path["owedAtEndMinor"]):
            problems.append(f"billed_is_not_collected_and_owed:{name}")
        rows.append(
            {
                **shock,
                "closing": path["closing"],
                "changeAtEndMinor": str(int(path["closing"][-1]) - int(calm["closing"][-1])),
                "firstReserveBreach": path["firstReserveBreach"],
            }
        )
    held = {(r["delay"], r["late"], r["cut"]): [int(x) for x in r["closing"]] for r in rows}
    for (delay, late, cut), closing in held.items():
        for worse in (
            held.get((delay, late, _next(CUTS, cut))),
            held.get((delay, _next(LATE, late), cut)),
            held.get((_next(DELAYS, delay), late, cut)),
        ):
            if worse is not None and any(b > a for a, b in zip(closing, worse, strict=True)):
                problems.append(f"a_harder_shock_helps:cut={cut} late={late} delay={delay}")
    limits = [break_even(base, late=late, delay=delay) for delay, late in itertools.product(DELAYS, LATE)]
    found = [m for m in limits if m["status"] == "found"]
    pairs = [shocked(base, cut=m["cutPpm"] - less, late=m["late"], delay=m["delay"]) for m in found for less in (1, 0)]
    asked = [_breaks_reserve(p) for p in _paths(pairs, checkout)] if pairs else []
    for i, m in enumerate(found):
        if asked[2 * i : 2 * i + 2] != [False, True]:
            problems.append(f"break_even_not_confirmed:late={m['late']} delay={m['delay']}")
    body = {
        "schema": "gefi.model.scenario-stress.v1",
        "judged": "product" if checkout else "independent_reference",
        "spec_digest": digest(base),
        "rows": rows,
        "break_even": limits,
        "problems": problems,
        "hypothetical": True,
        "probabilities": "none_given",
        "evidence_class": "synthetic_benchmark",
        "qualified": False,
        "state": "failed" if problems else "passed",
    }
    return {**body, "digest": digest(body)}


def _next(steps: tuple[int, ...], at: int) -> int | None:
    place = steps.index(at) + 1
    return steps[place] if place < len(steps) else None
