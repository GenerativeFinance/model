"""The financial models of the first specialists, registered for the shared evaluation in `capability`.

An invariant follows from the published meaning of the outputs. A relation follows from arithmetic: what a change of the
input must do. Neither was read from a kernel, and neither needs an expected amount.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

from .adapters import ADAPTERS
from .adapters import FAULTS as _FAULTS
from .adapters import GENERATORS as _GENERATORS
from .canonical import digest, load, sha256_hex
from .capability import Answer, Capability, Dataset, Engine, Field, Oracle, Registry
from .corporate import reference as cash
from .corporate.runner import CASES, generated, load_cases
from .credit import CREDIT, CREDIT_FAULTS, CREDIT_GENERATORS, LONG_NUMBERS
from .derivation import oracles
from .evidence import bind
from .venture import reference as venture
from .venture.engines import FURTHER, MODELS, PINNED, ProductEngine, pinned_at

Json = dict[str, Any]
Holds = Callable[[Json, Json], bool]
# How this module names a calculation, and how the reference and the probe of the product do.
OPERATIONS: dict[str, Callable[[Any], Json]] = {
    "GF-M31/plan": venture.startup,
    "GF-M32/valuation": venture.valuation,
    "GF-M38/runway": cash.runway,
    "GF-M49/period": cash.working_capital,
    "GF-M49/forecast": cash.forecast,
    "GF-M49/collections": cash.collections,
}
_PROBE = {"GF-M31/plan": "GF-M31", "GF-M32/valuation": "GF-M32", "GF-M38/runway": "GF-M38"}
_SOURCES = tuple(Path(m.__file__ or "") for m in (cash, venture))


KERNELS = PINNED | FURTHER
GENERATORS = _GENERATORS | CREDIT_GENERATORS
FAULTS = _FAULTS | CREDIT_FAULTS


def reference_answer(name: str, value: Json) -> Answer:
    """The first reference where there is one, and otherwise the second derivation."""
    if name not in OPERATIONS:
        return oracles.calculate(name, value)
    try:
        return {"value": OPERATIONS[name](value)}
    except cash.Refused as error:
        return {"error": error.code}


def _joined(second: Any, first: Any) -> Any:
    """The first reference, filled up with the fields that only the second derivation calculates."""
    if isinstance(second, dict) and isinstance(first, dict):
        return second | {k: _joined(second[k], v) if k in second else v for k, v in first.items()}
    if isinstance(second, list) and isinstance(first, list) and len(second) == len(first):
        return [_joined(a, b) for a, b in zip(second, first, strict=True)]
    return first


def _full_answer(name: str, value: Json) -> Answer:
    first, second = reference_answer(name, value), oracles.calculate(name, value)
    return {"value": _joined(second["value"], first["value"])} if "value" in first and "value" in second else first


class ReferenceEngine:
    """The reference as the judged side. It shows that the cases can be met, and proves nothing about the product."""

    authority = "independent_reference"

    def __init__(self, edit: Callable[[str, Json, Answer], Answer] | None = None, name: str = "unchanged") -> None:
        """`edit` puts a fault into the answers, so that the evaluation itself can be tested. `name` identifies it."""
        self._edit = edit
        self.digest = digest(["catalogue.reference-engine", name])

    def batch(self, requests: list[tuple[str, Json]]) -> list[Answer]:
        out = [_full_answer(name, value) for name, value in requests]
        edit = self._edit
        return [edit(n, v, a) for (n, v), a in zip(requests, out, strict=True)] if edit else out


class PinnedProduct:
    """The product's kernels under the names of this catalogue."""

    def __init__(
        self, product: Path, edits: tuple[tuple[str, str, str], ...] = (), *, pinned: dict[str, str] | None = None
    ) -> None:
        self._engine = ProductEngine(product, edits, KERNELS if pinned is None else pinned)
        self.authority, self.digest = self._engine.authority, self._engine.digest

    def batch(self, requests: list[tuple[str, Json]]) -> list[Answer]:
        return self._engine.batch([(_PROBE.get(name, name), value) for name, value in requests])

    def close(self) -> None:
        self._engine.close()


def _oracle(name: str) -> Oracle:
    code = digest([name, *(sha256_hex(p.read_bytes()) for p in _SOURCES)])
    return Oracle(id=f"independent-reference:{name}", digest=code, answer=lambda value: reference_answer(name, value))


def _both(name: str) -> tuple[Oracle, ...]:
    """Two references by different authors and methods. An answer has to agree with both."""
    return (_oracle(name), oracles.second_oracle(name))


def _n(value: Any) -> int:
    return int(value)


def _changed(value: Json, change: Callable[[Json], None]) -> Json:
    out = deepcopy(value)
    change(out)
    return out


def _room(value: Any) -> bool:
    """Far enough from the engines' limits. At a limit, a change is refused, and that says nothing about a relation."""
    if isinstance(value, dict):
        return all(_room(v) for v in value.values())
    if isinstance(value, list):
        return len(value) < 100 and all(_room(v) for v in value)
    return not (isinstance(value, str) and value.lstrip("-").isdigit() and len(value) > 15)


# ---------------------------------------------------------------- GF-M38


def _walk(_: Json, out: Json) -> bool:
    """Every balance is the one before it, plus what came in, less what went out."""
    points = out["projection"]["points"]
    return all(
        _n(p["openingMinor"]) + _n(p["inflowsMinor"]) - _n(p["outflowsMinor"]) == _n(p["closingMinor"])
        and p["openingMinor"] == before["closingMinor"]
        and p["date"] >= before["date"]
        for before, p in itertools.pairwise(points)
    )


def _months_join(value: Json, out: Json) -> bool:
    rows = out["projection"]["periods"]
    chained = all(
        a["closingMinor"] == b["openingMinor"] and a["endExclusive"] == b["startDate"]
        for a, b in itertools.pairwise(rows)
    )
    ends = rows[-1]["closingMinor"] == out["projection"]["points"][-1]["closingMinor"]
    return chained and ends and rows[0]["openingMinor"] == value["cash"]["openingCashMinor"]


def _crossings(value: Json, out: Json) -> bool:
    points = out["projection"]["points"]
    limit = _n(value["cash"]["thresholdMinor"])
    low = next((p["date"] for p in points if _n(p["closingMinor"]) < limit), None)
    gone = next((p["date"] for p in points if _n(p["closingMinor"]) <= 0), None)
    found = out["projection"]
    return bool((found["thresholdCrossing"]["date"], found["zeroCashCrossing"]["date"]) == (low, gone))


def _closings(out: Json) -> list[int]:
    return [_n(p["closingMinor"]) for p in out["projection"]["periods"]]


def _more_opening(value: Json) -> tuple[Json, Holds] | None:
    if not _room(value):
        return None

    def add(v: Json) -> None:
        v["cash"]["openingCashMinor"] = str(_n(v["cash"]["openingCashMinor"]) + 777)

    return _changed(value, add), lambda a, b: [x + 777 for x in _closings(a)] == _closings(b)


def _more_funding(value: Json) -> tuple[Json, Holds] | None:
    """Money raised on the first day lifts every later balance by itself, and cash never runs out sooner."""
    if not _room(value):
        return None
    new = {"id": "relation", "date": value["cash"]["startDate"], "amountMinor": "123"}

    def later(a: Json, b: Json) -> bool:
        dates = [x["projection"]["zeroCashCrossing"]["date"] or "9999" for x in (a, b)]
        return dates[1] >= dates[0] and [x + 123 for x in _closings(a)] == _closings(b)

    return _changed(value, lambda v: v["funding"].append(new)), later


def _split_event(value: Json) -> tuple[Json, Holds] | None:
    """Two halves on one day are the same cash as the whole, so no month may end differently."""
    if not value["cash"]["events"] or not _room(value):
        return None

    def split(v: Json) -> None:
        first = v["cash"]["events"][0]
        half = _n(first["amountMinor"]) // 2
        v["cash"]["events"].append({**first, "id": "relation_half", "amountMinor": str(half)})
        first["amountMinor"] = str(_n(first["amountMinor"]) - half)

    return _changed(value, split), lambda a, b: _closings(a) == _closings(b)


# ---------------------------------------------------------------- GF-M49


def _income_and_cash(_: Json, out: Json) -> bool:
    """Cash is income less what working capital took."""
    income, change = _n(out["operatingIncomeBeforeOtherExpensesMinor"]), _n(out["changeWorkingCapitalMinor"])
    return income - change == _n(out["cashGeneratedMinor"]) and out["reconciliationResidualMinor"] == "0"


def _balances(value: Json, out: Json) -> bool:
    def level(b: Json) -> int:
        return _n(b["receivablesMinor"]) + _n(b["inventoryMinor"]) - _n(b["payablesMinor"])

    first, last = level(value["opening"]), level(out["closing"])
    shown = [_n(out[k]) for k in ("openingWorkingCapitalMinor", "closingWorkingCapitalMinor")]
    needs = [_n(out[k]) for k in ("fundingGapLevelMinor", "incrementalFundingNeedMinor")]
    return shown == [first, last] and needs == [max(0, last), max(0, last - first)]


def _collected_more(value: Json) -> tuple[Json, Holds] | None:
    """One more unit collected: cash up by one, receivables down by one, the income unchanged."""
    left = _n(value["opening"]["receivablesMinor"]) + _n(value["creditSalesMinor"])
    if left - _n(value["collectionsMinor"]) - _n(value["receivableWriteoffsMinor"]) < 1:
        return None

    def add(v: Json) -> None:
        v["collectionsMinor"] = str(_n(v["collectionsMinor"]) + 1)

    def holds(a: Json, b: Json) -> bool:
        name = "operatingIncomeBeforeOtherExpensesMinor"
        less = _n(a["closing"]["receivablesMinor"]) - _n(b["closing"]["receivablesMinor"])
        return (_n(b["cashGeneratedMinor"]) - _n(a["cashGeneratedMinor"]), less) == (1, 1) and a[name] == b[name]

    return _changed(value, add), holds


def _chained(value: Json, out: Json) -> bool:
    before = value["opening"]
    for given, row in zip(value["periods"], out["periods"], strict=True):
        if not (_income_and_cash(given, row) and _balances({"opening": before}, row)):
            return False
        before = row["closing"]
    return bool(before == out["closing"])


def _idle_period(value: Json) -> tuple[Json, Holds] | None:
    """A day in which nothing happens makes no cash and leaves every balance as it was."""
    last = value["periods"][-1]
    if not _room(value):
        return None
    end = cash.calendar(last["endExclusive"])
    idle = {k: "0" for k in last if k.endswith("Minor")}
    idle |= {"startDate": end.isoformat(), "endExclusive": end.fromordinal(end.toordinal() + 1).isoformat()}

    def holds(a: Json, b: Json) -> bool:
        return bool(a["closing"] == b["closing"] and b["periods"][-1]["cashGeneratedMinor"] == "0")

    return _changed(value, lambda v: v["periods"].append(idle)), holds


def _buckets(value: Json, out: Json) -> bool:
    total = sum(_n(i["unpaidMinor"]) for i in value["invoices"])
    parts = sum(_n(v) for v in out["amountByStatusMinor"].values())
    return total == parts == _n(out["openingReceivablesMinor"]) and len(out["rows"]) == len(value["invoices"])


def _invoice_order(value: Json) -> tuple[Json, Holds] | None:
    if len(value["invoices"]) < 2:
        return None
    turned = _changed(value, lambda v: v["invoices"].reverse())
    return turned, lambda a, b: bool(a["amountByStatusMinor"] == b["amountByStatusMinor"])


# ---------------------------------------------------------------- GF-M31 and GF-M32


def _statements(_: Json, out: Json) -> bool:
    """Equity is cash and receivables, and profit is revenue less every cost."""
    costs = ("costOfRevenueMinor", "operatingExpenseMinor", "hiringCostMinor")
    return all(
        _n(p["closingEquityMinor"]) == _n(p["closingCashMinor"]) + _n(p["closingReceivablesMinor"])
        and _n(p["netIncomeMinor"]) == _n(p["recognizedRevenueMinor"]) - sum(_n(p[c]) for c in costs)
        for p in out["periods"]
    )


def _equity_moves(_: Json, out: Json) -> bool:
    rows = out["periods"]
    return all(
        _n(b["closingEquityMinor"]) - _n(a["closingEquityMinor"])
        == _n(b["netIncomeMinor"]) + _n(b["equityFundingMinor"])
        for a, b in itertools.pairwise(rows)
    )


def _projection_and_statements(value: Json, out: Json) -> bool:
    """The cash plan and the statements are two views of one account, and the gap follows from its lowest point."""
    months = [(p["startDate"], p["closingCashMinor"]) for p in out["periods"]]
    plan = [(p["startDate"], p["closingMinor"]) for p in out["projection"]["periods"]]
    lowest = min(_n(p["closingMinor"]) for p in out["projection"]["points"])
    gap = max(0, _n(value["thresholdMinor"]) - lowest)
    residuals = ("receivableResidualMinor", "balanceSheetResidualMinor", "cashResidualMinor")
    zero = all(p[k] == "0" for p in out["periods"] for k in residuals)
    return months == plan and gap == _n(out["additionalFundingToThresholdMinor"]) and zero


def _startup_opening(value: Json) -> tuple[Json, Holds] | None:
    if not _room(value):
        return None

    def add(v: Json) -> None:
        v["openingCashMinor"] = str(_n(v["openingCashMinor"]) + 777)

    def holds(a: Json, b: Json) -> bool:
        same = all(x["netIncomeMinor"] == y["netIncomeMinor"] for x, y in zip(a["periods"], b["periods"], strict=True))
        cash_a, cash_b = ([_n(p["closingCashMinor"]) for p in o["periods"]] for o in (a, b))
        return same and [x + 777 for x in cash_a] == cash_b

    return _changed(value, add), holds


def _price(value: Json, out: Json) -> bool:
    """Undefined has no price at all. Otherwise the money before and the investment make the money after."""
    before, after = out["impliedPreMoneyMinor"], out["impliedPostMoneyMinor"]
    if out["computationStatus"] == "undefined":
        return before is None and after is None
    return _n(before) + _n(value["investmentMinor"]) == _n(after)


def _retained(value: Json, out: Json) -> bool:
    left = Fraction(1)
    for row in value["dilutionRounds"]:
        left *= 1 - Fraction(row["dilutionPpm"], 1_000_000)
    found = out["retention"]
    return left == Fraction(_n(found["numerator"]), _n(found["denominator"]))


def _all_tenfold(value: Json) -> tuple[Json, Holds] | None:
    """A company ten times as large at the same terms is worth ten times as much, up to the last rounded unit."""
    names = ("investmentMinor", "exitMetricMinor", "exitNetDebtMinor")
    if not _room(value):
        return None

    def grow(v: Json) -> None:
        for name in names:
            v[name] = str(_n(v[name]) * 10)

    def holds(a: Json, b: Json) -> bool:
        if a["computationStatus"] == "undefined":
            return bool(b["computationStatus"] == "undefined")
        return abs(_n(b["impliedPostMoneyMinor"]) - 10 * _n(a["impliedPostMoneyMinor"])) <= 5

    return _changed(value, grow), holds


# ---------------------------------------------------------------- the register

_M = "money"
CAPABILITIES = (
    Capability(
        "GF-M31",
        MODELS["GF-M31"],
        "plan",
        _both("GF-M31/plan"),
        (
            *(
                Field(f"periods.*.{name}", _M)
                for name in (
                    "recognizedRevenueMinor",
                    "receiptsMinor",
                    "netIncomeMinor",
                    "closingCashMinor",
                    "closingReceivablesMinor",
                    "closingEquityMinor",
                )
            ),
            Field("periods.*.activeCustomers", "integer"),
            Field("periods.*.startDate", "date"),
            Field("projection.zeroCashCrossing.date", "date", nullable=True),
            Field("additionalFundingToThresholdMinor", _M),
        ),
        {
            "statements_agree": _statements,
            "equity_moves_with_profit_and_funding": _equity_moves,
            "projection_and_statements_agree": _projection_and_statements,
        },
        {"opening_cash_moves_every_balance": _startup_opening},
        (("currency", "currency"), ("minorDigits", "minorDigits"), ("scenarioId", "scenarioId")),
    ),
    Capability(
        "GF-M32",
        MODELS["GF-M32"],
        "valuation",
        _both("GF-M32/valuation"),
        (
            Field("impliedPostMoneyMinor", _M, nullable=True),
            Field("impliedPreMoneyMinor", _M, nullable=True),
            Field("exitEquityValueExactMinor", "fraction"),
            Field("retention", "fraction"),
        ),
        {"price_and_investment_add_up": _price, "retention_is_the_product": _retained},
        {"ten_times_the_company": _all_tenfold},
        (("currency", "currency"), ("minorDigits", "minorDigits")),
    ),
    Capability(
        "GF-M38",
        MODELS["GF-M38"],
        "runway",
        _both("GF-M38/runway"),
        (
            Field("projection.points.*.closingMinor", _M),
            Field("projection.points.*.date", "date"),
            Field("projection.periods.*.closingMinor", _M),
            Field("projection.zeroCashCrossing.date", "date", nullable=True),
            Field("projection.thresholdCrossing.date", "date", nullable=True),
            Field("projection.currentNetBurnMinor", _M),
            Field("hiringCostByPeriodMinor.*", _M),
        ),
        {"balances_chain": _walk, "months_join": _months_join, "first_crossing": _crossings},
        {
            "opening_cash_moves_every_balance": _more_opening,
            "funding_helps_from_its_day": _more_funding,
            "a_split_payment_is_the_payment": _split_event,
        },
        (("cash.currency", "projection.currency"), ("cash.minorDigits", "projection.minorDigits")),
    ),
    Capability(
        "GF-M49",
        "working-capital-1.0.0",
        "period",
        _both("GF-M49/period"),
        (
            *(Field(f"closing.{name}", _M) for name in cash.BALANCES),
            Field("cashGeneratedMinor", _M),
            Field("incrementalFundingNeedMinor", _M),
            Field("cashEvent.date", "date"),
            Field("periodDays", "integer"),
        ),
        {"income_and_cash_agree": _income_and_cash, "levels_come_from_balances": _balances},
        {"one_more_collected": _collected_more},
        (("currency", "currency"), ("minorDigits", "minorDigits"), ("currency", "cashEvent.currency")),
    ),
    Capability(
        "GF-M49",
        "working-capital-1.0.0",
        "forecast",
        _both("GF-M49/forecast"),
        (Field("periods.*.cashGeneratedMinor", _M), Field("closing.receivablesMinor", _M)),
        {"each_period_opens_where_the_last_closed": _chained},
        {"an_idle_day_changes_nothing": _idle_period},
        (("currency", "periods.0.currency"), ("minorDigits", "periods.0.minorDigits")),
    ),
    Capability(
        "GF-M49",
        "working-capital-1.0.0",
        "collections",
        _both("GF-M49/collections"),
        (
            Field("openingReceivablesMinor", _M),
            Field("rows.*.unpaidMinor", _M),
            Field("rows.*.collectionDate", "date", nullable=True),
        ),
        {"every_invoice_is_in_one_bucket": _buckets},
        {"order_of_invoices_does_not_matter": _invoice_order},
    ),
    *ADAPTERS,
    *CREDIT,
)


# Models that fail at the pinned commit. They run when asked for by name, and give no evidence.
HELD_BACK = {
    "GF-M81/expected-loss@ecl-1.0.0": "stops on valid portfolios such as four loans of 30 years, see ADAPTERS.md",
}
ACCEPTED = tuple(c for c in CAPABILITIES if c.key not in HELD_BACK)


def registry() -> Registry:
    return Registry(CAPABILITIES)


_CORPORATE = {
    "GF-M38/runway": "runway",
    "GF-M49/period": "working_capital",
    "GF-M49/forecast": "forecast",
    "GF-M49/collections": "collections",
}


def _periods(rng: random.Random) -> Json:
    """A chain of periods in which every balance stays at zero or above, because the model refuses the others."""
    stock = {name: rng.randint(0, 10**6) for name in cash.BALANCES}
    out: Json = {"currency": "USD", "minorDigits": 2, "opening": {k: str(v) for k, v in stock.items()}, "periods": []}
    day = cash.calendar("2026-01-01")
    for _ in range(rng.randint(1, 6)):
        end = day.fromordinal(day.toordinal() + rng.choice([1, 28, 31, 90]))
        sales, bought = rng.randint(0, 10**6), rng.randint(0, 10**6)
        owed, held = stock["receivablesMinor"] + sales, stock["inventoryMinor"] + bought
        credit = rng.randint(0, bought)
        due = stock["payablesMinor"] + credit
        got, sold, paid = rng.randint(0, owed), rng.randint(0, held), rng.randint(0, due)
        lost, spoiled = rng.randint(0, owed - got), rng.randint(0, held - sold)
        flows = {
            "creditSalesMinor": sales,
            "collectionsMinor": got,
            "receivableWriteoffsMinor": lost,
            "inventoryPurchasesMinor": bought,
            "costOfSalesMinor": sold,
            "inventoryWritedownsMinor": spoiled,
            "creditPurchasesMinor": credit,
            "supplierPaymentsMinor": paid,
        }
        dates = {"startDate": day.isoformat(), "endExclusive": end.isoformat()}
        out["periods"].append(dates | {k: str(v) for k, v in flows.items()})
        stock = dict(zip(cash.BALANCES, (owed - got - lost, held - sold - spoiled, due - paid), strict=True))
        day = end
    return out


def _sweep(name: str, base: list[Json], count: int, seed: int) -> list[Json]:
    """Generated inputs. They have no hand value, only the oracle, the invariants and the relations."""
    make = _periods if name == "GF-M49/forecast" else GENERATORS.get(name)
    if make:
        rng = random.Random(f"{name}:{seed}")  # noqa: S311 - reproducible inputs, not secrets
        made = [make(rng) for _ in range(count)]
    elif name in _CORPORATE:
        made = [r["input"] for r in generated(seed, count) if r["op"] == _CORPORATE[name]]
    else:
        rng = random.Random(f"{name}:{seed}")  # noqa: S311 - reproducible inputs, not secrets
        made = [_varied(deepcopy(base[0]["input"]), rng) for _ in range(count)]
    return [{"case_id": f"generated-{seed}-{i:03d}", "input": value} for i, value in enumerate(made)]


def _varied(value: Json, rng: random.Random) -> Json:
    """Another valid company: other amounts and rates on the dates of the base case."""

    def walk(node: Json) -> None:
        for key, item in node.items():
            if isinstance(item, dict):
                walk(item)
            elif isinstance(item, list):
                for part in item:
                    walk(part)
            elif key.endswith("Minor"):
                node[key] = str(rng.choice([1, rng.randint(1, 10**4), rng.randint(1, 10**9)]))
            elif key.endswith("Ppm") and key not in ("valuePpm", "exitMultiplePpm"):
                node[key] = rng.choice([0, 500_000, rng.randint(0, 999_999)])
            elif key in ("leads", "openingCustomers", "collectionDelayDays"):
                node[key] = rng.randint(0, 90)

    walk(value)
    return value


def dataset(item: Capability, *, sweep: int = 0, seed: int = 20261227) -> Dataset:
    """The committed cases of a capability, and `sweep` generated ones. Their author also wrote the harness."""
    held = _committed(item)
    if not sweep:
        return held
    more = _sweep(f"{item.model}/{item.operation}", list(held.cases), sweep, seed)
    return replace(held, revision=f"v1+{sweep}@{seed}", cases=(*held.cases, *more))


_QUANT = CASES.parent / "quant"
_DERIVED = (CASES / "derivation.v1.json", _QUANT / "derivation.v1.json", _QUANT / "credit.v1.json")


def _derived(name: str) -> list[Json]:
    """The hand cases of the second derivation. What only an invariant can compare is left to the invariant."""
    rows = [c for path in _DERIVED for c in load(path)["cases"] if c["operation"] == name]
    return [{"case_id": c["case_id"], "input": c["input"], "expected": _asked(name, c["expected"])} for c in rows]


def _asked(name: str, expected: Json) -> Json:
    if "error" in expected:
        return {"error": oracles.code(name, expected["error"])}
    # Displayed numbers and the volatility: `display_is_the_rounded_figure` and `certificate`.
    return {k: v for k, v in expected.items() if k != "volatility" and not k.startswith(("display.", "constraintRep"))}


def _committed(item: Capability) -> Dataset:
    """The cases of both authors. Both are software, and nobody else has reviewed a case."""
    name = f"{item.model}/{item.operation}"
    second = _derived(name)
    if name in GENERATORS:
        return Dataset(f"derived:{name}", "v1", tuple(second), author="second derivation (AI)")
    first = _first_cases(item, name)
    author = f"{first.author} and second derivation (AI)"
    return replace(first, revision="v2", cases=(*first.cases, *second), author=author)


def _first_cases(item: Capability, name: str) -> Dataset:
    if name in _CORPORATE:
        rows = [c for c in load_cases() if c["operation"] == _CORPORATE[name] and c["convention"] == "aligned"]
        cases = [{"case_id": c["case_id"], "input": c["input"], "expected": _paths(c["expected"])} for c in rows]
        return Dataset(f"corporate:{_CORPORATE[name]}", "v1", tuple(cases), author="session-5 (AI)")
    book = load(CASES / "venture.v1.json")
    node = {"GF-M31": "startup", "GF-M32": "valuation"}[item.model]
    from .venture.runner import changed

    seen, found = set(), []
    for case in book["cases"]:
        value = next(n["input"] for n in changed(book["manifest"], case["changes"])["nodes"] if n["node"] == node)
        hand = dict(case["expected"]["amounts"].get(node, {}).items())
        if digest(value) not in seen or hand:
            seen.add(digest(value))
            found.append({"case_id": case["case_id"], "input": value, "expected": hand})
    return Dataset(f"venture:{node}", "v1", tuple(found), author="session-5 (AI)")


def _paths(expected: Json) -> Json:
    """A case that only says "this is accepted" gives no value to compare."""
    return {} if "$" in expected else expected


def run(engine: Engine, wanted: str | None = None, *, sweep: int = 0) -> Json:
    """Every accepted capability, each with its own report. One that is held back has to be asked for by name."""
    from .capability import evaluate

    known = registry()
    names = [k for k in known.names() if (k not in HELD_BACK if wanted is None else k == wanted)]
    items = [next(c for c in CAPABILITIES if c.key == name) for name in names]
    reports = [evaluate(item, engine, dataset(item, sweep=sweep)) for item in items]
    states = {r["state"] for r in reports}
    return {
        "schema": "gefi.model.capability-run.v1",
        "authority": engine.authority,
        "reports": reports,
        "held_back": HELD_BACK if wanted is None else {},
        "qualified": False,
        "state": "failed"
        if "failed" in states or not reports
        else ("passed" if states == {"passed"} else "inconclusive"),
    }


def evidence(product: Path, commit: str, wanted: str | None = None, *, sweep: int = 0) -> Json:
    """The evaluation of the pinned kernels, bound to the commit that holds exactly these files."""
    pinned_at(product, commit, KERNELS)
    engine = PinnedProduct(product)
    try:
        reports = run(engine, wanted, sweep=sweep)["reports"]
    finally:
        engine.close()
    return bind(reports, [c for c in CAPABILITIES if c.key == wanted] or ACCEPTED, commit=commit, kernels=KERNELS)


# Which model a fault of `adapters` is in.
_JUDGED = {
    "lease": "GF-M47",
    "estate": "GF-M19",
    "portfolio": "GF-M02",
    "comparison": "GF-M79",
    "loss": "GF-M81",
    "debt": "GF-M48",
}


def faults(product: Path, *, sweep: int = 40) -> Json:
    """Each fault goes into a copy of one kernel. The evaluation of its model has to fail."""

    def one(name: str) -> Json:
        item = next(c for c in CAPABILITIES if c.model == _JUDGED[name.split("-")[0]])
        # GF-M81 fails without a fault too. Its known cause goes first, or every fault would seem to be seen.
        known = (LONG_NUMBERS,) if item.model == "GF-M81" else ()
        engine = PinnedProduct(product, (*known, FAULTS[name]))
        try:
            report = run(engine, item.key, sweep=sweep)["reports"][0]
        finally:
            engine.close()
        seen = report["state"] == "failed" and engine.authority == "unpinned"
        return {"id": name, "capability": item.key, "failures": report["failures"], "seen": seen}

    rows = [one(name) for name in FAULTS]
    missed = [r["id"] for r in rows if not r["seen"]]
    state = "failed" if missed else "passed"
    return {"schema": "gefi.model.capability-faults.v1", "rows": rows, "missed": missed, "state": state}
