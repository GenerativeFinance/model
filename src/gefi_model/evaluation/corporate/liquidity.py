"""From working capital to a cash path and to the money that has to be raised, with the engines doing every sum.

GF-M49 says how much cash each period leaves. GF-M38 walks it through the calendar. The need is read from that walk
and then proved by asking GF-M38 twice more: with this amount the limit holds, with one unit less it does not.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

from ..canonical import EvalError, digest

Json = dict[str, Any]
Calculate = Callable[[str, Json], Json]
"""`(model/operation, input) -> {"value": ...} | {"error": code}`."""
WORKING, CASH = "GF-M49/forecast", "GF-M38/runway"


def check(working: Json, cash: Json) -> None:
    """Refuses inputs whose sums would be exact and meaningless."""
    path = cash["cash"]
    if working["currency"] != path["currency"]:
        raise EvalError("currency_mismatch", "nothing is converted")
    if working["minorDigits"] != path["minorDigits"]:
        raise EvalError("scale_mismatch")
    if not working["periods"]:
        raise EvalError("records_missing", "no working-capital period")
    starts = [p["startDate"] for p in working["periods"]]
    ends = [p["endExclusive"] for p in working["periods"]]
    if starts[0] != path["startDate"] or starts[1:] != ends[:-1]:
        raise EvalError("periods_incompatible", "the periods must begin with the cash path and leave no gap")
    if any(d[8:] != "01" for d in (*starts, *ends)) or _months(starts[0], ends[-1]) != path["horizonMonths"]:
        raise EvalError("periods_incompatible", "both must cover the same whole months")
    if (path["monthlyReceiptsMinor"], path["monthlyPaymentsMinor"]) != ("0", "0"):
        raise EvalError("cash_counted_twice", "operating cash comes from the working-capital periods")


def _months(first: str, last: str) -> int:
    return (int(last[:4]) - int(first[:4])) * 12 + int(last[5:7]) - int(first[5:7])


def _value(calculate: Calculate, name: str, value: Json) -> Json:
    answer = calculate(name, value)
    if "value" not in answer:
        raise EvalError("engine_refused", f"{name}: {answer.get('error')}")
    found: Json = answer["value"]
    return found


def plan(working: Json, cash: Json, calculate: Calculate) -> Json:
    check(working, cash)
    periods = _value(calculate, WORKING, working)["periods"]
    joined = deepcopy(cash)
    joined["cash"]["events"] += [{"id": f"working_{i}", **p["cashEvent"]} for i, p in enumerate(periods)]
    path = _value(calculate, CASH, joined)["projection"]
    threshold = int(cash["cash"]["thresholdMinor"])
    held = _held(path["points"])
    lowest = min(held, key=lambda p: (int(p["closingMinor"]), p["date"]))
    need = max(0, threshold - int(lowest["closingMinor"]))
    first = next((p["date"] for p in held if int(p["closingMinor"]) < threshold), None)
    return {
        "schema": "gefi.model.liquidity-plan.v1",
        "currency": path["currency"],
        "minorDigits": path["minorDigits"],
        "closingMinor": [p["closingMinor"] for p in path["periods"]],
        "lowest": {"date": lowest["date"], "closingMinor": lowest["closingMinor"]},
        "zeroCashDate": path["zeroCashCrossing"]["date"],
        "fundingNeedMinor": str(need),
        # After this day the limit is already broken. Money that comes later repairs the balance, not the breach.
        "neededBy": first,
        "proof": _proof(joined, need, threshold, calculate),
        "lineage": {"working_capital_input": digest(working), "cash_input": digest(joined), "cash_path": digest(path)},
        "authority": "synthetic_calculation",
    }


def _held(points: list[Json]) -> list[Json]:
    """Balances at the end of a day. The opening balance is one, unless something is posted on the first day."""
    return points[1:] if len(points) > 1 and points[1]["date"] == points[0]["date"] else points


def _proof(joined: Json, need: int, threshold: int, calculate: Calculate) -> Json:
    """Whether the limit is kept with the need and broken with one unit less, both according to the engine."""

    def kept(amount: int) -> bool:
        value = deepcopy(joined)
        if amount:  # the engine refuses funding of nothing
            value["funding"].append({"id": "need", "date": value["cash"]["startDate"], "amountMinor": str(amount)})
        points = _value(calculate, CASH, value)["projection"]["points"]
        return all(int(p["closingMinor"]) >= threshold for p in _held(points))

    return {"kept_with_need": kept(need), "broken_with_one_less": None if need == 0 else not kept(need - 1)}
