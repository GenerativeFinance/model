"""Several futures of one company, and where every reported amount comes from.

A scenario may change assumptions. It may not change facts, such as the opening cash, or the scenarios would describe
different companies. Funding and hires are given once and go to both models that use them. Every amount in the result
names the receipt and the place in the engine's answer that it was read from, and `verify` calculates it again.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from copy import deepcopy
from typing import Any

from ..canonical import EvalError, digest, load
from ..corporate.runner import CASES, at, same
from .compose import compose, seal
from .engines import Engine

Json = dict[str, Any]
_FIELDS = {"id", "rationale", "startup", "valuation", "funding", "hires"}
ASSUMPTIONS = {
    "startup": re.compile(
        r"periods\.\d+\.(leads|conversionPpm|operatingExpenseMinor)"
        r"|churnPpm|grossMarginPpm|collectionDelayDays|monthlyPriceMinor"
    ),
    "valuation": re.compile(r"exitMetricMinor|exitMultiplePpm|exitNetDebtMinor|investmentMinor|dilutionRounds"),
}
# What a reader is shown, and where the engine says it.
FIGURES = {
    "closing_cash": ("startup", "periods.-1.closingCashMinor"),
    "lowest_funding_need": ("startup", "additionalFundingToThresholdMinor"),
    "zero_cash_date": ("startup", "projection.zeroCashCrossing.date"),
    "runway_closing_cash": ("runway", "projection.periods.-1.closingMinor"),
    "pre_money": ("valuation", "impliedPreMoneyMinor"),
    "post_money": ("valuation", "impliedPostMoneyMinor"),
}


def book() -> Json:
    out: Json = load(CASES / "venture-scenarios.v1.json")
    return out


def apply(manifest: Json, scenario: Json) -> Json:
    if set(scenario) != _FIELDS or not scenario["id"] or not scenario["rationale"].strip():
        raise EvalError("scenario_fields")
    out = deepcopy(manifest)
    inputs = {n["node"]: n["input"] for n in out["nodes"]}
    for node, allowed in ASSUMPTIONS.items():
        for path, value in scenario[node].items():
            if not allowed.fullmatch(path):
                raise EvalError("scenario_changes_a_fact", f"{node}.{path}")
            *way, last = path.split(".")
            place: Any = inputs[node]
            for step in way:
                items = isinstance(place, list)
                if items and int(step) >= len(place):
                    raise EvalError("scenario_path_unknown", f"{node}.{path}")
                place = place[int(step) if items else step]
            place[last] = deepcopy(value)
    for name in ("funding", "hires"):
        if scenario[name] is not None:
            inputs["startup"][name] = deepcopy(scenario[name])
            inputs["runway"][name] = deepcopy(scenario[name])
    out["scenario_id"] = inputs["startup"]["scenarioId"] = inputs["runway"]["fundingScenarioId"] = scenario["id"]
    out["composition_id"] = f"{manifest['composition_id']}.{scenario['id']}"
    return seal(out)


def _place(answer: Json, path: str) -> str:
    """The path with the last period written out, so that it can be looked up without this module."""
    if ".-1." not in path:
        return path
    rows, rest = path.split(".-1.")
    return f"{rows}.{len(at(answer, rows)) - 1}.{rest}"


def figures(result: Json) -> Json:
    """The reported amounts with their lineage. Nothing is reported from an engine that refused."""
    out: Json = {}
    for name, (node, path) in FIGURES.items():
        answer, receipt = result["answers"].get(node, {}), result["receipts"].get(node)
        if "value" not in answer or receipt is None:
            out[name] = {"value": None, "state": "unavailable", "receipt": None, "path": None}
            continue
        place = _place(answer["value"], path)
        value = at(answer["value"], place)
        if value == "<absent>":
            raise EvalError("figure_missing", f"{node}.{place}")
        out[name] = {"value": value, "state": "calculated", "receipt": receipt["digest"], "path": f"{node}.{place}"}
    return out


def timing(manifest: Json, result: Json) -> list[Json]:
    """For each funding event, what the cash path was like when the money came. Read from GF-M38's own points."""
    answer = result["answers"]["runway"]
    if "value" not in answer:
        return []
    value = next(n["input"] for n in manifest["nodes"] if n["node"] == "runway")
    limit, points = int(value["cash"]["thresholdMinor"]), answer["value"]["projection"]["points"]
    out = []
    for item in sorted(value["funding"], key=lambda f: (f["date"], f["id"])):
        before = [int(p["closingMinor"]) for p in points if p["date"] < item["date"]] or [
            int(points[0]["closingMinor"])
        ]
        on_day = next((int(p["closingMinor"]) for p in points[1:] if p["date"] == item["date"]), None)
        if min(before) <= 0:
            state = "after_cash_ran_out"
        elif min(before) < limit:
            state = "after_the_limit_was_broken"
        elif on_day is not None and on_day - int(item["amountMinor"]) <= 0:
            state = "just_in_time"  # without it, the same day ends with nothing
        else:
            state = "in_time"
        out.append({"id": item["id"], "date": item["date"], "state": state, "lowest_before": str(min(before))})
    return out


def run(manifest: Json, scenarios: Iterable[Json], engine: Engine, *, workspace: str) -> Json:
    """All scenarios of one company. A figure is compared across scenarios only where both compositions reconcile."""
    held = list(scenarios)
    if len({s["id"] for s in held}) != len(held) or not held:
        raise EvalError("scenario_duplicate")
    made = {s["id"]: apply(manifest, s) for s in held}
    results = {name: compose(m, engine, workspace=workspace) for name, m in made.items()}
    rows = {}
    for name, result in results.items():
        rows[name] = {
            "state": result["state"],
            "findings": result["findings"],
            "figures": figures(result),
            "funding": timing(made[name], result),
            "warnings": result["warnings"],
            "manifest_digest": result["manifest_digest"],
            "result_digest": result["result_digest"],
            "order": result["order"],
        }
    first = held[0]["id"]
    body = {
        "schema": "gefi.model.venture-scenarios.v1",
        "engine_digest": engine.digest,
        "authority": engine.authority,
        "scenarios": rows,
        "against": first,
        "changes": {n: _change(rows[first], rows[n]) for n in rows if n != first},
        # A probability belongs to a person. Without one there is no expected value, and none is made up.
        "expected_value": "withheld:no_probabilities",
        "evidence_class": "synthetic_benchmark",
        "qualified": False,
        "state": "reconciled" if all(r["state"] == "reconciled" for r in rows.values()) else "not_reconciled",
    }
    return {**body, "digest": digest(body)}


def _change(base: Json, other: Json) -> Json:
    if not base["state"] == other["state"] == "reconciled":
        return {"state": "stopped", "figures": {}}
    out = {}
    for name, item in base["figures"].items():
        left, right = item["value"], other["figures"][name]["value"]
        if name != "zero_cash_date" and None not in (left, right):
            out[name] = str(int(right) - int(left))
    return {"state": "compared", "figures": out}


def verify(report: Json, manifest: Json, scenarios: Iterable[Json], engine: Engine, *, workspace: str) -> list[str]:
    """Calculates every scenario again and looks each amount up at the place that the report names."""
    body = {k: v for k, v in report.items() if k != "digest"}
    problems = [] if digest(body) == report["digest"] else ["report_altered"]
    if engine.digest != report["engine_digest"]:
        return [*problems, "other_engine"]
    held = {s["id"]: s for s in scenarios}
    if set(held) != set(report["scenarios"]):
        return [*problems, "other_scenarios"]
    for name, row in report["scenarios"].items():
        result = compose(apply(manifest, held[name]), engine, workspace=workspace)
        receipts = {node: r["digest"] for node, r in result["receipts"].items()}
        for figure, item in row["figures"].items():
            if item["state"] != "calculated":
                if item["value"] is not None:
                    problems.append(f"no_source:{name}.{figure}")
                continue
            node, path = item["path"].split(".", 1)
            if item["receipt"] != receipts.get(node):
                problems.append(f"other_receipt:{name}.{figure}")
            elif not same(at(result["answers"][node].get("value"), path), item["value"]):
                problems.append(f"not_what_the_engine_says:{name}.{figure}")
        if row["result_digest"] != result["result_digest"]:
            problems.append(f"other_result:{name}")
    return sorted(set(problems))


def judge(report: Json, expected: Json) -> list[str]:
    """The hand values of the fixture."""
    out = []
    for name, want in expected.items():
        row = report["scenarios"][name]
        found = {k: row["figures"][k]["value"] for k in want["figures"]}
        out += [f"{name}.{k}" for k, v in want["figures"].items() if not same(found[k], v)]
        states = {f["id"]: f["state"] for f in row["funding"]}
        out += [] if states == want["funding"] else [f"{name}.funding"]
        out += [] if row["state"] == want["state"] else [f"{name}.state"]
    return out
