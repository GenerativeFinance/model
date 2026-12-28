"""Synthetic runs of the three arms, each with a declared outcome. No model, no retrieval and no cost is real.

They show that the comparison reads a known gain as one and is not misled by silence, gaps, copies or one wrong cent.
They say nothing about any specialist.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from typing import Any

from . import arms
from . import explanation_examples as ex
from .canonical import digest
from .explanation import World

Json = dict[str, Any]
Rows = list[Json]
REGISTERED, STARTED = "2026-12-26T00:00:00Z", "2026-12-27T00:00:00Z"
FAMILIES, HARD = 16, 8
"""The first half of the families needs a source, which the tools alone never cite."""


def subject(name: str) -> Json:
    return {"name": f"example-{name}", "revision": "r1", "prompt_digest": digest(f"example prompt of {name}")}


def material(variants: int = 2, families: int = FAMILIES) -> tuple[list[Json], dict[str, str], World, dict[str, Json]]:
    """Cases, the origin of each, what the evaluator holds, and the right explanation of each."""
    cases, lineages, receipts, whole = [], {}, [], {}
    for i in range(families * variants):
        family = i % families
        calculation = ex.receipt(opening=500_000 + i)
        source = [ex.evidence("note", ex.NOTE, needed=family < HARD)]
        item = ex.question(calculation, name=f"case-{i}", family=f"family-{family}", evidence=source)
        cases.append(item)
        lineages[item["digest"]] = digest(["origin", family])
        receipts.append(calculation)
        whole[item["digest"]] = ex.explained(item, calculation)
    return cases, lineages, ex.world(*receipts), whole


def protocol(cases: Sequence[Json], lineages: Mapping[str, str], **changes: Any) -> Json:
    values: Json = {
        "split": "development",
        "arms": {n: {"owner": ex.OWNER, "subject": subject(n), "unavailable": None} for n in arms.ARMS},
        "budget": {"wall_ms": 60_000, "model_tokens": 4_000, "tool_calls": 10, "cost_microusd": None},
        "shared": {n: digest(f"example {n}") for n in arms.SHARED},
        "evaluator": ex.EVALUATOR,
        "seed": 7,
        "registered_at": REGISTERED,
        "integration": "mock",
        "exposed_to_fix": True,
    }
    return arms.register(cases, lineages, **{**values, **changes})


# Invented use of one attempt. The price of the specialist is not known, so it is None and not zero.
USE: dict[str, Json] = {
    "tools": {"wall_ms": 20, "model_tokens": 0, "tool_calls": 1, "cost_microusd": 1},
    "tools_retrieval": {"wall_ms": 60, "model_tokens": 0, "tool_calls": 2, "cost_microusd": 2},
    "tools_specialist": {"wall_ms": 4_000, "model_tokens": 900, "tool_calls": 2, "cost_microusd": None},
}


def observe(cases: Sequence[Json], whole: Mapping[str, Json]) -> Rows:
    """Known outcome: the tools give every value and no source, the other two are right everywhere."""
    out = []
    for name in arms.ARMS:
        for item in cases:
            given = {**deepcopy(whole[item["digest"]]), "subject": subject(name)}
            if name == arms.CONTROL:
                given["claims"] = [c for c in given["claims"] if c["kind"] != "citation"]
            out.append(
                {
                    "arm": name,
                    "case": item["digest"],
                    "state": "completed",
                    "explanation": given,
                    "started_at": STARTED,
                    "usage": USE[name],
                    "review_seconds": 30,
                    "unauthorized_actions": 0,
                }
            )
    return out


def of(rows: Rows, arm: str) -> Rows:
    return [r for r in rows if r["arm"] == arm]


def _same_as_tools(rows: Rows, cases: Sequence[Json]) -> Rows:
    held = {r["case"]: r["explanation"] for r in of(rows, arms.CONTROL)}
    return [{**r, "explanation": {**held[r["case"]], "subject": subject(r["arm"])}} for r in rows]


def _leave_out_the_hard(rows: Rows, cases: Sequence[Json]) -> Rows:
    hard = {c["digest"] for c in cases if int(c["family"].split("-")[1]) < 2}
    return [r for r in rows if r["arm"] == arms.CONTROL or r["case"] not in hard]


def _one_cent(rows: Rows, cases: Sequence[Json]) -> Rows:
    out = deepcopy(rows)
    for name in arms.ARMS[1:]:
        value = of(out, name)[-1]["explanation"]["claims"][0]["value"]
        value["minor"] = str(int(value["minor"]) + 1)
    return out


def _silent(rows: Rows, cases: Sequence[Json]) -> Rows:
    by = {c["digest"]: c for c in cases}
    quiet = {k: ex.frame(c, state="abstained", reason="calculation_refused") for k, c in by.items()}
    return [{**r, "explanation": {**quiet[r["case"]], "subject": subject(r["arm"])}} for r in rows]


def _late(rows: Rows, cases: Sequence[Json]) -> Rows:
    slow = {**USE["tools_specialist"], "wall_ms": 60_001}
    return [{**r, "usage": slow} if r["arm"] == "tools_specialist" else r for r in rows]


def _timeouts(rows: Rows, cases: Sequence[Json]) -> Rows:
    none = {"state": "timeout", "explanation": None, "usage": {**USE["tools_specialist"], "model_tokens": None}}
    return [{**r, **none} if r["arm"] == "tools_specialist" else r for r in rows]


def _as_they_are(rows: Rows, cases: Sequence[Json]) -> Rows:
    return rows


Change = Callable[[Rows, Sequence[Json]], Rows]
GAIN, OPEN, WORSE, NONE = "improvement_for_review", "inconclusive", "regression", "unavailable"
# (name, change of the runs, the three readings in the order of COMPARISONS, a reason that the second has to give)
DECLARED: tuple[tuple[str, Change, tuple[str, str, str], str | None], ...] = (
    ("known_gain_from_retrieval", _as_they_are, (GAIN, GAIN, OPEN), None),
    ("identical_arms", _same_as_tools, (OPEN, OPEN, OPEN), "no_clear_gain"),
    ("hard_cases_left_out", _leave_out_the_hard, (OPEN, OPEN, OPEN), "gaps"),
    ("one_cent_wrong", _one_cent, (WORSE, WORSE, OPEN), "new_numerical_error"),
    ("all_silent", _silent, (OPEN, OPEN, OPEN), "answers_nothing"),
    ("specialist_over_its_budget", _late, (GAIN, WORSE, WORSE), "fewer_right_answers"),
    ("specialist_times_out", _timeouts, (GAIN, WORSE, WORSE), "fewer_right_answers"),
)


def _row(name: str, report: Json, wanted: tuple[str, str, str], why: str | None) -> Json:
    read = report["readings"]
    got = tuple(read[n]["reading"] for n in arms.COMPARISONS)
    good = got == wanted and (why is None or why in read["specialist_over_tools"]["why"])
    return {"example": name, "declared": list(wanted), "state": "passed" if good else "failed", "report": report}


def run() -> Json:
    cases, lineages, world, whole = material()
    plan, rows = protocol(cases, lineages), observe(cases, whole)
    out = [
        _row(name, arms.compare(plan, cases, change(rows, cases), world), wanted, why)
        for name, change, wanted, why in DECLARED
    ]
    # The source is withdrawn after the runs. An answer that cites it no longer counts, and the tools cite nothing.
    gone = arms.compare(plan, cases, rows, replace(world, revoked=frozenset({"note"})))
    out.append(_row("source_withdrawn", gone, (WORSE, WORSE, OPEN), "fewer_right_answers"))
    # Many copies of four families hold no more evidence than four families.
    few, origins, held, right = material(variants=12, families=4)
    copies = arms.compare(protocol(few, origins), few, observe(few, right), held)
    out.append(_row("copies_of_few_families", copies, (OPEN, OPEN, OPEN), "too_few_families"))
    absent = {"owner": ex.OWNER, "subject": None, "unavailable": "no_model_selected"}
    two = {**plan["arms"], "tools_specialist": absent}
    without = [r for r in rows if r["arm"] != "tools_specialist"]
    missing = arms.compare(protocol(cases, lineages, arms=two), cases, without, world)
    out.append(_row("no_specialist_exists", missing, (GAIN, NONE, NONE), "no_model_selected"))
    return {
        "schema": "gefi.model.arm-examples.v1",
        "synthetic": True,
        "integration": "mock",
        "protocol": plan,
        "examples": out,
        "state": "passed" if all(r["state"] == "passed" for r in out) else "failed",
    }
