"""Run the hand cases through an engine, compare every amount with the expected one and with the reference."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from statistics import median_low
from typing import Any

from ..canonical import digest, load
from ..corporate.reference import _first_of_month, calendar, collections
from ..corporate.runner import CASES, at, differences, same
from .compose import compose, seal
from .engines import MODELS, Engine, ProductEngine, ReferenceEngine
from .reference import startup

Json = dict[str, Any]
# Short names of the comparisons, as the cases use them.
NAMES = {
    "startup.opening_cash": "opening_cash",
    "startup.closing_cash": "closing_cash",
    "startup.hiring_cost": "hiring_cost",
    "startup.zero_cash_date": "zero_cash_date",
    "startup.funding": "funding",
    "startup.round": "round",
    "valuation.pre_money_and_investment": "value",
}


def load_cases() -> Json:
    out: Json = load(CASES / "venture.v1.json")
    return out


def changed(manifest: Json, changes: list[Any]) -> Json:
    out = deepcopy(manifest)
    for path, value in changes:
        *way, last = path.split(".")
        place: Any = out
        for step in way:
            place = place[int(step) if isinstance(place, list) else step]
        place[last] = deepcopy(value)
    return seal(out)


def judge(case: Json, result: Json, second: Json) -> list[str]:
    """`second` is the same composition calculated by the reference."""
    want, out = case["expected"], []
    rows = {NAMES[r["left"]]: r["state"] for r in result["comparisons"]}
    seen = {
        "findings": sorted({f["code"] for f in result["findings"]}),
        "stopped": sorted(n for n, s in rows.items() if s == "stopped"),
        "unreconciled": sorted(n for n, s in rows.items() if s == "unreconciled"),
        "warnings": [w["code"] for w in result["warnings"]],
    }
    out += [f"{key}: {seen[key]} instead of {want[key]}" for key in seen if seen[key] != want[key]]
    for node, fields in want["amounts"].items():
        value = result["answers"][node].get("value")
        out += [f"hand:{node}.{path}" for path, wanted in fields.items() if not same(at(value, path), wanted)]
    for node, answer in second["answers"].items():
        found = result["answers"][node]
        if "error" in answer or "error" in found:
            out += [] if answer.get("error") == found.get("error") else [f"reference:{node}.error"]
        else:
            out += [f"reference:{node}.{p}" for p in differences(answer["value"], found["value"])]
    return out


class _Bridged:
    """The reference has no invoice rows of its own, so GF-M38 takes the operating cash of the judged engine."""

    authority = ReferenceEngine.authority
    digest = ReferenceEngine.digest

    def __init__(self, engine: Engine) -> None:
        self._engine, self._reference = engine, ReferenceEngine()

    def __call__(self, model: str, value: Json) -> Json:
        answer = self._reference(model, value)
        if model != "GF-M31" or "error" in answer:
            return answer
        return {"value": {**answer["value"], **_invoices(value)}}


def _invoices(value: Json) -> Json:
    """Collection rows from the independent collections reference."""
    end = _first_of_month(calendar(value["startDate"]), len(value["periods"])).isoformat()
    common = {
        "currency": value["currency"],
        "minorDigits": value["minorDigits"],
        "asOfDate": value["startDate"],
        "endExclusive": end,
        "delayDays": value["collectionDelayDays"],
    }
    sold = [
        {
            "id": f"revenue_{i}",
            "dueDate": _day_before(row["endExclusive"]),
            "unpaidMinor": row["recognizedRevenueMinor"],
            "currency": value["currency"],
        }
        for i, row in enumerate(startup(value)["periods"])
    ]
    return {
        "openingInvoiceStates": collections({**common, "invoices": value["openingInvoices"]}),
        "generatedInvoiceStates": collections({**common, "invoices": sold}),
    }


def _day_before(text: str) -> str:
    return (date.fromisoformat(text) - timedelta(days=1)).isoformat()


def reference_engine() -> Engine:
    return _Bridged(ReferenceEngine())


# One fault in one product kernel each. A fault that GF-M31 and GF-M38 share leaves them in agreement with each other.
FAULTS: dict[str, tuple[str, str, str]] = {
    "one-cent-in-cash": (
        "cash",
        "if amounts[field] < 0:",
        "amounts[field] += field == 'openingCashMinor'\n        if amounts[field] < 0:",
    ),
    "cost-sign": ("startup", "str(-checked(cogs + opex))", "str(checked(cogs + opex))"),
    "churn-before-first-month": ("startup", "        if i:\n", "        if i >= 0:\n"),
    "funding-counted-as-profit": ("startup", "equity + profit + funding", "equity + profit + 2 * funding"),
    "gap-from-last-balance": (
        "startup",
        'min(amount(p["closingMinor"]) for p in projection["points"])',
        'amount(projection["points"][-1]["closingMinor"])',
    ),
    "hire-days-inclusive": (
        "runway",
        "(min(b, last) - max(a, first)).days)",
        "(min(b, last) - max(a, first)).days - 1)",
    ),
    "dilution-ignored": ("vc_valuation", "post = exit_equity * retention / goal", "post = exit_equity / goal"),
    "pre-money-adds-round": (
        "vc_valuation",
        "checked(post_rounded - investment)",
        "checked(post_rounded + investment)",
    ),
    "debt-ignored": ("vc_valuation", "enterprise - net_debt", "enterprise"),
}


def faults(product: Path) -> Json:
    """Each fault goes into a copy of the product's kernels. Expected values must see it, agreement need not."""
    book = load_cases()
    cases, second = book["cases"], reference_engine()

    def one(name: str) -> Json:
        engine = ProductEngine(product, (FAULTS[name],))
        trusted = _Trusted(engine)
        seen, agreed = [], True
        try:
            for case in cases:
                m = changed(book["manifest"], case["changes"])
                result = compose(m, trusted, workspace=m["workspace"])
                if judge(case, result, compose(m, second, workspace=m["workspace"])):
                    seen.append(case["case_id"])
                if case["case_id"] == "V01-clean":
                    agreed = result["state"] == "reconciled"
        finally:
            engine.close()
        return {"id": name, "seen_by": seen, "models_still_agree": agreed, "refused_as": engine.authority}

    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(one, FAULTS))
    missed = [r["id"] for r in rows if not r["seen_by"] or r["refused_as"] != "unpinned"]
    return {
        "schema": "gefi.model.venture-faults.v1",
        "rows": rows,
        "missed": missed,
        "seen_only_by_expected_values": [r["id"] for r in rows if r["models_still_agree"]],
        "state": "failed" if missed else "passed",
    }


class _Trusted:
    """Lets a faulty kernel through the identity check, so that the check behind it can be measured."""

    authority = "seeded_fault"

    def __init__(self, engine: ProductEngine) -> None:
        self._engine, self.digest = engine, engine.digest

    def __call__(self, model: str, value: Json) -> Json:
        return self._engine(model, value)


def benchmark(engine: Engine, repeat: int = 5) -> Json:
    """Cold composition against replay of kept answers. Times are of this machine and prove nothing else."""
    book = load_cases()
    m = changed(book["manifest"], [])
    space = m["workspace"]
    cold = [compose(m, engine, workspace=space) for _ in range(repeat)]
    warm = [compose(m, engine, workspace=space, kept=cold[0]) for _ in range(repeat)]
    return {
        "schema": "gefi.model.venture-benchmark.v1",
        "authority": engine.authority,
        "result_digests": sorted({r["result_digest"] for r in [*cold, *warm]}),
        "calls": {"cold": len(cold[0]["measured"]["calls"]), "replay": len(warm[0]["measured"]["calls"])},
        "each_call": cold[0]["measured"]["calls"],
        "median_microseconds": {
            "cold": median_low(r["measured"]["microseconds"] for r in cold),
            "replay": median_low(r["measured"]["microseconds"] for r in warm),
        },
        "state": "passed" if len({r["result_digest"] for r in [*cold, *warm]}) == 1 else "failed",
    }


def run(engine: Engine | None = None, *, reverse: bool = False) -> Json:
    """All cases. Without an engine the reference is checked against the hand values, which proves no product."""
    book = load_cases()
    second = reference_engine()
    judged = engine or second
    space = book["manifest"]["workspace"]
    rows = []
    for case in reversed(book["cases"]) if reverse else book["cases"]:
        manifest = changed(book["manifest"], case["changes"])
        if reverse:
            manifest["links"].reverse()
        result = compose(manifest, judged, workspace=space)
        wrong = judge(case, result, compose(manifest, second, workspace=space))
        rows.append(
            {
                "case_id": case["case_id"],
                "problems": wrong,
                "state": "failed" if wrong else "passed",
                "output_digests": {n: r["output_digest"] for n, r in sorted(result["receipts"].items())},
                "result_digest": None if reverse else result["result_digest"],
            }
        )
    rows.sort(key=lambda r: str(r["case_id"]))
    return {
        "schema": "gefi.model.venture-run.v1",
        "models": MODELS,
        "authority": judged.authority,
        "engine_digest": judged.digest,
        "cases_digest": digest(book),
        "rows": rows,
        "evidence_class": "synthetic_benchmark",
        "blinded": False,
        "qualified": False,
        "state": "failed" if any(r["problems"] for r in rows) else "passed",
    }
