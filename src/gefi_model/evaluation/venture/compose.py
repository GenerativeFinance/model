"""Join GF-M31, GF-M32 and GF-M38 for one company and compare what they say about the same facts.

An engine calculates every amount. This module orders the calls, hands the operating cash of GF-M31 to GF-M38, binds
each answer to a receipt and compares. It adds or subtracts only to show a difference, and that difference is never
used to fill a gap. A comparison whose inputs cannot be trusted is stopped, and the others go on.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ..canonical import EvalError, digest, identical
from .engines import MODELS, Engine

SCHEMA = "gefi.model.venture-composition.v1"
Json = dict[str, Any]
_FIELDS = {
    "schema",
    "composition_id",
    "workspace",
    "company",
    "scenario_id",
    "currency",
    "minor_digits",
    "basis_date",
    "nodes",
    "depends",
    "round",
    "exit_metric",
    "flows",
    "disclosures",
    "links",
}
_NODE = {"node", "model_id", "model_version", "workspace", "company", "input_digest", "input"}
ROLES = {"startup": "GF-M31", "valuation": "GF-M32", "runway": "GF-M38"}


# ---------------------------------------------------------------- what can be compared


@dataclass(frozen=True)
class Endpoint:
    """One figure with its meaning. Two figures may be compared only when unit and time basis agree."""

    node: str
    unit: str  # money, money_series or date
    basis: str  # opening, months, horizon, round or valuation
    read: Callable[[Mapping[str, Json], Json], Any]
    needs: tuple[str, ...] = ()  # disclosures


def _sum(rows: Iterable[Json], field: str = "amountMinor") -> str:
    return str(sum(int(row[field]) for row in rows))


def _round_items(m: Json) -> list[Json]:
    wanted = set(m["round"]["funding_ids"])
    return [f for f in _input(m, "startup")["funding"] if f["id"] in wanted]


def _input(m: Json, node: str) -> Json:
    found: Json = next(n["input"] for n in m["nodes"] if n["node"] == node)
    return found


_OPENING, _FORECAST, _FUNDING = ("opening_cash_source",), ("forecast_basis",), ("funding_status",)
_VALUE = ("exit_metric_basis", "target_return_basis")
ENDPOINTS = {
    "startup.opening_cash": Endpoint(
        "startup", "money", "opening", lambda o, m: _input(m, "startup")["openingCashMinor"], _OPENING
    ),
    "runway.opening_cash": Endpoint(
        "runway", "money", "opening", lambda o, m: _input(m, "runway")["cash"]["openingCashMinor"], _OPENING
    ),
    "startup.closing_cash": Endpoint(
        "startup",
        "money_series",
        "months",
        lambda o, m: [p["closingCashMinor"] for p in o["startup"]["periods"]],
        _FORECAST,
    ),
    "runway.closing_cash": Endpoint(
        "runway",
        "money_series",
        "months",
        lambda o, m: [p["closingMinor"] for p in o["runway"]["projection"]["periods"]],
        _FORECAST,
    ),
    "startup.hiring_cost": Endpoint(
        "startup",
        "money_series",
        "months",
        lambda o, m: [p["hiringCostMinor"] for p in o["startup"]["periods"]],
        _FORECAST,
    ),
    "runway.hiring_cost": Endpoint(
        "runway", "money_series", "months", lambda o, m: list(o["runway"]["hiringCostByPeriodMinor"]), _FORECAST
    ),
    "startup.zero_cash_date": Endpoint(
        "startup",
        "date",
        "horizon",
        lambda o, m: o["startup"]["projection"]["zeroCashCrossing"]["date"],
        _FORECAST,
    ),
    "runway.zero_cash_date": Endpoint(
        "runway", "date", "horizon", lambda o, m: o["runway"]["projection"]["zeroCashCrossing"]["date"], _FORECAST
    ),
    "startup.funding": Endpoint(
        "startup",
        "money",
        "horizon",
        lambda o, m: _sum(o["startup"]["periods"], "equityFundingMinor"),
        _FUNDING,
    ),
    "runway.funding": Endpoint(
        "runway", "money", "horizon", lambda o, m: _sum(_input(m, "runway")["funding"]), _FUNDING
    ),
    "startup.round": Endpoint("startup", "money", "round", lambda o, m: _sum(_round_items(m)), _FUNDING),
    "valuation.investment": Endpoint(
        "valuation", "money", "round", lambda o, m: _input(m, "valuation")["investmentMinor"], _FUNDING
    ),
    "valuation.post_money": Endpoint(
        "valuation", "money", "valuation", lambda o, m: o["valuation"]["impliedPostMoneyMinor"], _VALUE
    ),
    "valuation.pre_money_and_investment": Endpoint(
        "valuation",
        "money",
        "valuation",
        lambda o, m: (
            None
            if o["valuation"]["impliedPreMoneyMinor"] is None
            else str(int(o["valuation"]["impliedPreMoneyMinor"]) + int(_input(m, "valuation")["investmentMinor"]))
        ),
        _VALUE,
    ),
}
REQUIRED_LINKS = (
    ("startup.opening_cash", "runway.opening_cash"),
    ("startup.closing_cash", "runway.closing_cash"),
    ("startup.hiring_cost", "runway.hiring_cost"),
    ("startup.zero_cash_date", "runway.zero_cash_date"),
    ("startup.funding", "runway.funding"),
    ("startup.round", "valuation.investment"),
    ("valuation.pre_money_and_investment", "valuation.post_money"),
)


# ---------------------------------------------------------------- the manifest


def order(nodes: Iterable[str], depends: Iterable[Sequence[str]]) -> list[str]:
    """Calculation order, by name where there is a choice. A cycle has none."""
    waiting: dict[str, set[str]] = {name: set() for name in nodes}
    for source, target in depends:
        if source not in waiting or target not in waiting:
            raise EvalError("dependency_unknown", f"{source} -> {target}")
        waiting[target].add(source)
    out: list[str] = []
    while waiting:
        ready = sorted(name for name, needs in waiting.items() if not needs - set(out))
        if not ready:
            raise EvalError("dependency_cycle", ", ".join(sorted(waiting)))
        out.append(ready[0])
        del waiting[ready[0]]
    return out


def seal(manifest: Json) -> Json:
    """Fill in the input digests of a manifest that is being written. Approval belongs after this step."""
    out = deepcopy(manifest)
    for node in out["nodes"]:
        node["input_digest"] = digest(node["input"])
    return out


# What this module reads from an input itself. The kernels check the rest, so a gap here is refused before any call.
_READ = {
    "startup": (
        *("currency", "minorDigits", "scenarioId", "startDate", "openingCashMinor"),
        *("periods", "funding", "hires"),
    ),
    "runway": (
        *("fundingScenarioId", "funding", "hires", "cash.currency", "cash.minorDigits", "cash.startDate"),
        *("cash.horizonMonths", "cash.events", "cash.openingCashMinor"),
        *("cash.monthlyReceiptsMinor", "cash.monthlyPaymentsMinor"),
    ),
    "valuation": ("currency", "minorDigits", "valuationDate", "exitDate", "investmentMinor"),
}
_LISTS = {"periods", "funding", "hires", "cash.events"}


def _present(node: Json, path: str) -> None:
    value = node["input"]
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            raise EvalError("input_field_missing", f"{node['node']}.{path}")
        value = value[key]
    if path in _LISTS and not isinstance(value, list):
        raise EvalError("input_field_missing", f"{node['node']}.{path} is not a list")


def check_manifest(m: Json, *, workspace: str) -> list[str]:
    """Refuses what makes the whole composition meaningless. Returns the calculation order."""
    if set(m) != _FIELDS or m["schema"] != SCHEMA or any(set(n) != _NODE for n in m["nodes"]):
        raise EvalError("manifest_fields")
    if {n["node"]: n["model_id"] for n in m["nodes"]} != ROLES or len(m["nodes"]) != len(ROLES):
        raise EvalError("manifest_nodes", "exactly one startup, one valuation and one runway node")
    for node in m["nodes"]:
        if not node["workspace"] == m["workspace"] == workspace:
            raise EvalError("workspace_mismatch", node["node"])
        if node["company"] != m["company"]:
            raise EvalError("company_mismatch", node["node"])
        if node["model_version"] != MODELS[node["model_id"]]:
            raise EvalError("model_version_unsupported", f"{node['node']}: {node['model_version']}")
        if node["input_digest"] != digest(node["input"]):
            raise EvalError("input_identity_mismatch", node["node"])
        for path in _READ[node["node"]]:
            _present(node, path)
    for link in m["links"]:
        if len(link) != 2 or not set(link) <= set(ENDPOINTS):
            raise EvalError("link_unknown", " = ".join(map(str, link)))
        left, right = (ENDPOINTS[name] for name in link)
        if (left.unit, left.basis) != (right.unit, right.basis):
            raise EvalError("link_incompatible", f"{link[0]} is {left.unit} per {left.basis}, {link[1]} is not")
    return order(ROLES, m["depends"])


def _month_after(start: str, months: int) -> str:
    first = date.fromisoformat(start)
    total = first.year * 12 + first.month - 1 + months
    return date(total // 12, total % 12 + 1, 1).isoformat()


def findings(m: Json) -> list[tuple[str, str, str]]:
    """(code, node, what). Every comparison that touches the node is stopped, and no other."""
    out: list[tuple[str, str, str]] = []
    startup, runway, value = (_input(m, name) for name in ("startup", "runway", "valuation"))
    cash = runway["cash"]
    for name, facts in (("startup", startup), ("runway", cash), ("valuation", value)):
        if facts["currency"] != m["currency"]:
            out.append(("currency_mismatch", name, facts["currency"]))
        if facts["minorDigits"] != m["minor_digits"]:
            out.append(("scale_mismatch", name, str(facts["minorDigits"])))
    scenarios = {"startup": startup["scenarioId"], "runway": runway["fundingScenarioId"]}
    out += [("scenario_mismatch", n, s) for n, s in scenarios.items() if s != m["scenario_id"]]

    # Periods. All three start on one basis date, and the two forecasts cover the same months.
    for name, start in (("startup", startup["startDate"]), ("runway", cash["startDate"])):
        if start != m["basis_date"]:
            out.append(("mixed_periods", name, f"starts on {start}"))
    if value["valuationDate"] != m["basis_date"]:
        out.append(("mixed_periods", "valuation", f"valued on {value['valuationDate']}"))
    if len(startup["periods"]) != cash["horizonMonths"]:
        out.append(("mixed_periods", "runway", f"{cash['horizonMonths']} months instead of {len(startup['periods'])}"))
    metric = m["exit_metric"]
    first, last = metric["period_start"], metric["period_end_exclusive"]
    if last != _month_after(first, 12) or first[8:] != "01":
        out.append(("mixed_periods", "valuation", "the exit metric does not cover twelve whole months"))
    if last > value["exitDate"]:
        out.append(("mixed_periods", "valuation", "the exit metric ends after the exit"))

    # Each cash flow has one owner, and GF-M38 receives nothing a second time.
    owners: dict[str, list[str]] = {}
    for flow in m["flows"]:
        owners.setdefault(flow["id"], []).append(flow["owner"])
    for name, who in owners.items():
        if len(who) > 1:
            out += [("double_counted", node, f"{name} has {len(who)} owners") for node in sorted(set(who))]
    funding = startup["funding"] + runway["funding"]
    postings = [
        (node, item["id"])
        for node, facts in (("startup", startup), ("runway", runway))
        for item in facts["funding"] + facts["hires"]
    ]
    posted = set(postings)
    for node, name in postings:
        declared = owners.get(name, [])
        if not declared:
            out.append(("flow_without_owner", node, name))
        elif len(declared) == 1 and (declared[0], name) not in posted:
            out.append(("flow_owner_mismatch", node, f"{name} is not posted by {declared[0]}"))
    marks = {(f["date"], f["amountMinor"]) for f in funding}
    names = {f["id"] for f in funding} | {h["id"] for h in startup["hires"] + runway["hires"]}
    for event in cash["events"]:
        if event["id"] in names or (event["date"], event["amountMinor"]) in marks:
            out.append(("double_counted", "runway", f"event {event['id']} is also funding or hiring"))
    if ["startup", "runway"] in [list(d) for d in m["depends"]] and (
        cash["events"] or (cash["monthlyReceiptsMinor"], cash["monthlyPaymentsMinor"]) != ("0", "0")
    ):
        out.append(("double_counted", "runway", "operating cash comes from GF-M31 and from its own input"))
    for node, facts in (("startup", startup), ("runway", runway)):
        seen: set[tuple[str, str]] = set()
        for item in facts["funding"]:
            mark = (item["date"], item["amountMinor"])
            if mark in seen and not m["disclosures"].get("separate_tranches"):
                out.append(("double_counted", node, f"{item['id']} repeats a date and an amount"))
            seen.add(mark)
    missing = set(m["round"]["funding_ids"]) - {f["id"] for f in startup["funding"]}
    out += [("round_unknown", "valuation", name) for name in sorted(missing)]
    if any(f["date"] < value["valuationDate"] or f["date"] >= value["exitDate"] for f in _round_items(m)):
        out.append(("mixed_periods", "valuation", "the round is not between valuation and exit"))
    return out


# ---------------------------------------------------------------- calculation


def operating_events(plan: Json) -> list[Json]:
    """The dated operating cash of a GF-M31 answer. Funding and hiring stay out: GF-M38 holds them itself."""
    events = []
    for part in ("openingInvoiceStates", "generatedInvoiceStates"):
        events += [
            {
                "id": f"{part[:3]}_{row['id']}",
                "date": row["collectionDate"],
                "amountMinor": row["unpaidMinor"],
                "currency": plan["currency"],
            }
            for row in plan[part]["rows"]
            if row["collectionDate"] is not None
        ]
    for i, period in enumerate(plan["periods"]):
        last = date.fromisoformat(period["endExclusive"]) - timedelta(days=1)
        for field in ("costOfRevenueMinor", "operatingExpenseMinor"):
            events.append(
                {
                    "id": f"{field[:4]}_{i}",
                    "date": last.isoformat(),
                    "amountMinor": str(-int(period[field])),
                    "currency": plan["currency"],
                }
            )
    return events


def _receipt(m: Json, node: Json, engine: Engine, value: Json, answer: Json, before: list[str]) -> Json:
    body = {
        "schema": "gefi.model.venture-receipt.v1",
        "workspace": m["workspace"],
        "company": m["company"],
        "node": node["node"],
        "model_id": node["model_id"],
        "model_version": node["model_version"],
        "authority": engine.authority,
        "engine_digest": engine.digest,
        "input_digest": digest(value),
        "output_digest": digest(answer),
        "depends_on": before,
    }
    return {**body, "digest": digest(body)}


def _held(receipt: Json, expected: Json) -> None:
    """A kept answer may be used again only when everything it depends on is still the same."""
    body = {k: v for k, v in receipt.items() if k != "digest"}
    node = expected["node"]
    if digest(body) != receipt.get("digest") or expected["output_digest"] != receipt.get("output_digest"):
        raise EvalError("receipt_altered", node)
    if receipt.get("workspace") != expected["workspace"]:
        raise EvalError("workspace_mismatch", node)
    if not identical(receipt, expected):
        raise EvalError("receipt_stale", node)


def _check_kept(kept: Json, path: list[str]) -> None:
    for field in ("receipts", "answers"):
        entries = kept.get(field)
        if (
            not isinstance(entries, dict)
            or set(entries) != set(path)
            or not all(isinstance(entry, dict) for entry in entries.values())
        ):
            raise EvalError("result_altered", field)


def compose(m: Json, engine: Engine, *, workspace: str, kept: Json | None = None) -> Json:
    """`kept` is an earlier result. Its answers are then replayed without a call, or the replay is refused."""
    path = check_manifest(m, workspace=workspace)
    if engine.authority == "unpinned":
        raise EvalError("engine_not_pinned")
    if kept is not None:
        _check_kept(kept, path)
    began = time.perf_counter()
    nodes = {n["node"]: n for n in m["nodes"]}
    outputs: dict[str, Json] = {}
    answers: dict[str, Json] = {}
    receipts: dict[str, Json] = {}
    calls: list[Json] = []
    answer: Json
    for name in path:
        value = deepcopy(nodes[name]["input"])
        before = sorted(receipts[s]["digest"] for s, t in m["depends"] if t == name)
        refused = False
        if name == "runway" and ["startup", "runway"] in [list(d) for d in m["depends"]]:
            refused = "startup" not in outputs
            if not refused:
                value["cash"]["events"] += operating_events(outputs["startup"])
        if refused:
            answer = {"error": "UPSTREAM_REFUSED"}
        elif kept is not None:
            answer = kept["answers"][name]
        else:
            start = time.perf_counter()
            answer = engine(nodes[name]["model_id"], value)
            calls.append({"node": name, "microseconds": round((time.perf_counter() - start) * 1_000_000)})
        receipt = _receipt(m, nodes[name], engine, value, answer, before)
        if kept is not None:
            _held(kept["receipts"][name], receipt)
            if refused and not identical(kept["answers"][name], answer):
                raise EvalError("receipt_altered", name)
        answers[name], receipts[name] = answer, receipt
        if "value" in answer:
            outputs[name] = answer["value"]
    manifest_digest = digest(m)
    if kept is not None and kept.get("manifest_digest") != manifest_digest:
        raise EvalError("result_manifest_mismatch", m["composition_id"])
    result = {
        "schema": "gefi.model.venture-result.v1",
        "composition_id": m["composition_id"],
        "manifest_digest": manifest_digest,
        "order": path,
        "receipts": receipts,
        "answers": answers,
        **_compare(m, outputs, answers, receipts),
        "authority": engine.authority,
        "evidence_class": "synthetic_benchmark",
        "qualified": False,
    }
    result_digest = digest(result)
    if kept is not None:
        held_body = {k: v for k, v in kept.items() if k not in ("measured", "result_digest")}
        if kept.get("result_digest") != result_digest or not identical(held_body, result):
            raise EvalError("result_altered", m["composition_id"])
    return {
        **result,
        "result_digest": result_digest,
        # Timing differs from run to run, so it stays outside the digest.
        "measured": {"calls": calls, "microseconds": round((time.perf_counter() - began) * 1_000_000)},
    }


def _difference(unit: str, left: Any, right: Any) -> Any:
    if unit == "money":
        return str(int(right) - int(left))
    if unit == "money_series":
        return [str(int(b) - int(a)) for a, b in zip(left, right, strict=True)]
    return None


def _compare(m: Json, outputs: Json, answers: Json, receipts: Json) -> Json:
    found = findings(m)
    found += [("engine_refused", name, a["error"]) for name, a in answers.items() if "error" in a]
    declared = [tuple(link) for link in m["links"]]
    rows = []
    for link in [*declared, *(x for x in REQUIRED_LINKS if x not in declared)]:
        ends = [ENDPOINTS[name] for name in link]
        nodes = sorted({e.node for e in ends})
        why = sorted({code for code, node, _ in found if node in nodes})
        why += [f"undisclosed:{d}" for d in sorted({d for e in ends for d in e.needs}) if not m["disclosures"].get(d)]
        row: Json = {
            "left": link[0],
            "right": link[1],
            "unit": ends[0].unit,
            "state": "not_declared",
            "reasons": why,
            "left_value": None,
            "right_value": None,
            "difference": None,
            "receipts": [receipts[n]["digest"] for n in nodes],
        }
        rows.append(row)
        if link not in declared:
            continue
        if why:
            row["state"] = "stopped"
            continue
        left, right = (e.read(outputs, m) for e in ends)
        row.update(left_value=left, right_value=right)
        if left is None and right is None and ends[0].unit == "money":
            row["state"] = "undefined"  # an engine said that there is no value, and that is not zero
        elif identical(left, right):
            row.update(state="reconciled", difference=_difference(ends[0].unit, left, right))
        else:
            row["state"] = "unreconciled"
            if None not in (left, right) and (ends[0].unit != "money_series" or len(left) == len(right)):
                row["difference"] = _difference(ends[0].unit, left, right)
    states = {row["state"] for row in rows}
    return {
        "findings": [{"code": c, "node": n, "detail": d} for c, n, d in found],
        "comparisons": rows,
        "warnings": _warnings(m, outputs),
        "state": "reconciled" if states == {"reconciled"} and not found else "not_reconciled",
    }


def _warnings(m: Json, outputs: Json) -> list[Json]:
    """Facts that a reader must see although every figure agrees."""
    out = []
    empty = outputs.get("startup", {}).get("projection", {}).get("zeroCashCrossing", {}).get("date")
    for item in _input(m, "startup")["funding"]:
        if empty is not None and item["date"] > empty:
            out.append({"code": "funding_after_cash_ran_out", "flow": item["id"], "cash_out": empty})
    value = outputs.get("valuation", {})
    if value.get("computationStatus") == "undefined":
        out.append({"code": "valuation_undefined", "flow": None, "cash_out": None})
    elif value.get("feasibility") == "infeasible_ownership_above_one":
        out.append({"code": "round_cannot_reach_its_target", "flow": None, "cash_out": None})
    return out
