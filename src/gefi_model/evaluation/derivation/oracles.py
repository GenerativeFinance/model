"""The second derivations as oracles, and a list of what the published documents do not say.

Where the documents are silent, an author has to guess. A guess that differs from the product shows nothing about the
product, so those fields are left out here, by name. `*` as an error code means: this has to be refused, and no document
names the code.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any

from ..canonical import canonical_bytes, digest, sha256_hex
from ..capability import ANY_CODE, Answer, Oracle
from . import comparison, lease_buy, liquidation, portfolio, venture

Json = dict[str, Any]
HERE = Path(__file__).parent
_CORE = (
    "FX_REQUIRED",
    "EVENT_OUTSIDE_HORIZON",
    "STALE_SOURCE",
    "INVALID_DATE",
    "DUPLICATE_ID",
    "INVALID_ID",
    "EVENT_LIMIT",
    "UNSUPPORTED_POLICY",
    "FRACTIONAL_YEARS",
    "PERIOD_LIMIT",
    "INVALID_AMOUNT",
)
# The declaration of GF-M49 names its codes. The others of the first four models are in no document.
_ACCOUNTS = ("FX_REQUIRED", "PERIOD_LIMIT", "INVALID_DATE")

# Output fields that no document defines. `*` stands for each item of a list.
SILENT: dict[str, tuple[str, ...]] = {
    "GF-M31/plan": (
        "periods.*.bookingsMinor",  # new customers times price, or everything invoiced
        "projection.pendingReceiptsMinor",  # of the runway engine alone, or with the invoices due after the horizon
        "generatedInvoiceStates.rows.*.id",
    ),
    "GF-M02/portfolio": (
        "constraintReport",  # names and order of the lines. The certificate checks their content
        "volatility",  # approximate by definition. The certificate checks it
    ),
}
CODES: dict[str, tuple[str, ...]] = {
    "GF-M31/plan": _CORE,
    "GF-M32/valuation": _CORE,
    "GF-M38/runway": _CORE,
    "GF-M49/period": _ACCOUNTS,
    "GF-M49/forecast": _ACCOUNTS,
    "GF-M49/collections": _CORE,
    "GF-M19/liquidation": ("LEDGER_ID", "INVALID_DATE", "INVALID_INTEGER"),
    "GF-M47/lease-or-buy": ("LEASE_DEPOSIT_OR_TERMINATION_TERMS", "PERIOD_LIMIT", "INVALID_INTEGER", "DATE_RANGE"),
    "GF-M79/comparison": ("INVALID_INPUT", "CURRENCY_REQUIRED", "DUPLICATE_METRIC", "THRESHOLD_TERMS"),
}


def configuration_digest(value: Json) -> str:
    """What an answer has to carry to name its input: SHA-256 over canonical JSON. No document states the byte form."""
    return sha256(canonical_bytes(value)).hexdigest()


def solved(value: Json) -> Json:
    out = portfolio.solve(value)
    if "volatility" in out:
        out["volatility"] = repr(out["volatility"])  # a binary number travels as its shortest decimal text
    if out["computationStatus"] != "blocked":
        out["currency"] = value["market"]["currency"]
    return {**out, "configurationSha256": configuration_digest(value)}


def compared(value: Json) -> Json:
    """With the displayed numbers as facts, because that is where the product shows them."""
    out = comparison.scenario_comparison(value)
    if out["computationStatus"] != "computed":
        return out
    return {**out, "scenarioPayload": {"facts": facts(value)}, "configurationSha256": configuration_digest(value)}


def facts(value: Json) -> list[Json]:
    """The displayed numbers that follow from the documents: level, change and relative change of each metric."""
    shown = comparison.display_values(value)
    units = {r["metric"]: r["unit"] for r in value["scenario"]["results"]}
    rows = [(f"{m}-level", v) for m, v in shown["scenario"].items()]
    for m, v in shown["delta"].items():
        rows.append((f"{m}-delta-{'percentage-point' if units[m] == 'percent' else 'absolute'}", v))
    rows += [(f"{m}-delta-percent", v) for m, v in shown["relativePercent"].items()]
    rows += [(f"contributor-{k}", v) for k, v in shown["contributor"].items()]
    return [{"id": k, "value": v} for k, v in rows]


SECOND: dict[str, Callable[[Any], Json]] = {
    "GF-M31/plan": venture.startup,
    "GF-M32/valuation": venture.valuation,
    "GF-M38/runway": venture.runway,
    "GF-M49/period": venture.working_capital,
    "GF-M49/forecast": venture.forecast,
    "GF-M49/collections": venture.collections,
    "GF-M47/lease-or-buy": lease_buy.lease_vs_buy,
    "GF-M19/liquidation": liquidation.liquidation,
    "GF-M02/portfolio": solved,
    "GF-M79/comparison": compared,
}
_FILES: dict[str, tuple[str, ...]] = {
    "GF-M47/lease-or-buy": ("lease_buy",),
    "GF-M19/liquidation": ("liquidation", "lease_buy"),
    "GF-M02/portfolio": ("portfolio",),
    "GF-M79/comparison": ("comparison", "portfolio"),
}
REFUSALS = (venture.Refused, lease_buy.Refused, portfolio.Refused)


def calculate(name: str, value: Json) -> Answer:
    """The derivation as its author wrote it, with its guesses."""
    try:
        return {"value": SECOND[name](deepcopy(value))}
    except REFUSALS as error:
        return {"error": error.code}


def _drop(value: Any, path: str) -> None:
    head, _, rest = path.partition(".")
    if head == "*":
        for item in value if isinstance(value, list) else []:
            _drop(item, rest)
    elif isinstance(value, dict) and head in value:
        if rest:
            _drop(value[head], rest)
        else:
            del value[head]


def code(name: str, found: str) -> str:
    """The code if a document ties it to the case, and otherwise `*`."""
    return ANY_CODE if name == "GF-M02/portfolio" or found in CODES.get(name, ()) else found


def stated(name: str, value: Json) -> Answer:
    """The derivation without its guesses: only what the documents decide."""
    answer = calculate(name, value)
    if "error" in answer:
        return {"error": code(name, answer["error"])}
    out = answer["value"]
    for path in SILENT.get(name, ()):
        _drop(out, path)
    if name == "GF-M31/plan":
        _settled(out["openingInvoiceStates"])
        _settled(out["generatedInvoiceStates"])
    elif name == "GF-M49/collections":
        _settled(out)
    elif name == "GF-M19/liquidation":
        _ties(value, out)
    elif name == "GF-M79/comparison":
        out.pop("scenarioPayload", None)  # the order of facts is open. An invariant compares them by name
        out.pop("configurationSha256", None)
    elif name == "GF-M02/portfolio":
        out.pop("configurationSha256", None)
    return answer


def _settled(states: Json) -> None:
    """Whether an invoice of zero still has an age or an assumed date is not said."""
    for row in states["rows"]:
        if row["status"] == "settled":
            row.pop("ageDaysPastDue", None)
            row.pop("assumedCollectionDate", None)
            row.pop("collectionDate", None)


def _ties(value: Json, out: Json) -> None:
    """Two claims with the same remainder and one unit left: no document says who gets it. Totals stay comparable."""
    pool, claims = max(0, int(out["netEstateCashMinor"])), value["claims"]
    if out["unresolvedPriorityCount"]:
        return
    for rank in sorted({c["priority"] for c in claims}):
        tier = [i for i, c in enumerate(claims) if c["priority"] == rank]
        total = sum(int(claims[i]["allowedClaimMinor"]) for i in tier)
        if 0 < pool < total:
            shares = {i: Fraction(pool * int(claims[i]["allowedClaimMinor"]), total) for i in tier}
            rest = {i: s - s.numerator // s.denominator for i, s in shares.items()}
            left = int(sum(rest.values()))
            order = sorted(rest.values(), reverse=True)
            if left and order[left - 1] == order[left]:
                open_to_all = [i for i in tier if rest[i] == order[left]]
                for i in open_to_all:
                    for field in ("paidMinor", "reservedMinor", "unpaidUnreservedMinor", "cashRecoveryRatio"):
                        out["claims"][i].pop(field)
                if len({claims[i]["contested"] for i in open_to_all}) == 2:
                    out.pop("paidMinor"), out.pop("contestedReserveMinor")
        pool -= min(pool, total)


def second_oracle(name: str) -> Oracle:
    files = (*_FILES.get(name, ("venture",)), "oracles")
    return Oracle(
        id=f"second-derivation:{name}",
        digest=digest([name, *(sha256_hex((HERE / f"{f}.py").read_bytes()) for f in files)]),
        answer=lambda value: stated(name, value),
        silent=SILENT.get(name, ()),
    )
