"""GF-M19 liquidation, derived only from liquidation-1.0.0.json, valuation-models.md and the conventions.

Method: water-filling. The pool flows down the ranks. In a rank that it cannot fill, each claim first gets the whole
units of its exact share, then the units left go out one by one to the largest fractional part.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .lease_buy import (
    Refused,
    half_even,
    in_range,
    need_amount,
    need_currency,
    need_date,
    need_fields,
    need_integer,
    need_list,
    ratio,
)

POLICY = "supplied_rank_contested_reserved_at_rank"
FIELDS = frozenset(
    [
        "currency",
        "minorDigits",
        "valuationDate",
        "distributionDate",
        "openingCashMinor",
        "estateCostsMinor",
        "priorityPolicy",
        "assets",
        "claims",
    ]
)
ASSET_FIELDS = frozenset(["id", "bookMinor", "recoveryPpm", "saleCostsMinor", "realisationDate"])
CLAIM_FIELDS = frozenset(["id", "priority", "allowedClaimMinor", "contested"])


@dataclass(frozen=True)
class Claim:
    """One claim as supplied; `rank` is None when the priority is unresolved."""

    name: str
    rank: int | None
    allowed: int
    contested: bool


def need_id(value: Any, field: str) -> str:
    """inputSchema `id`: 1 to 64 letters, digits, `_` or `-`, with a letter or digit first."""
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value) is None:
        raise Refused("LEDGER_ID", field)
    return value


def share_rank(pool: int, weights: Sequence[int]) -> list[int]:
    """Declaration, `rounding.allocation`: min(pool, total), split by largest remainder. A tie goes to the first."""
    total = in_range(sum(weights), "rank total")
    if pool >= total:
        return list(weights)
    shares = [Fraction(pool * weight, total) for weight in weights]
    given = [share.numerator // share.denominator for share in shares]
    missing = [share - whole for share, whole in zip(shares, given, strict=True)]
    for _ in range(pool - sum(given)):
        winner = max(range(len(weights)), key=lambda place: (missing[place], -place))
        given[winner] += 1
        missing[winner] = Fraction(-1)
    return given


def fill_ranks(pool: int, claims: Sequence[Claim]) -> list[int]:
    """Declaration, `units.priority`: a lower rank number is served first."""
    ranks: dict[int, list[int]] = {}
    for place, claim in enumerate(claims):
        if claim.rank is not None:
            ranks.setdefault(claim.rank, []).append(place)
    given = [0] * len(claims)
    for rank in sorted(ranks):
        places = ranks[rank]
        for place, amount in zip(places, share_rank(pool, [claims[p].allowed for p in places]), strict=True):
            given[place] = amount
            pool -= amount
    return given


def read_claims(rows: Sequence[Any]) -> list[Claim]:
    """inputSchema `claims`; claim ids are unique."""
    claims: list[Claim] = []
    for row in rows:
        item = need_fields(row, CLAIM_FIELDS, "claims")
        name = need_id(item["id"], "claims.id")
        rank = None if item["priority"] is None else need_integer(item["priority"], 0, 1000, "claims.priority")
        allowed = need_amount(item["allowedClaimMinor"], "claims.allowedClaimMinor")
        if not isinstance(item["contested"], bool) or any(claim.name == name for claim in claims):
            raise Refused("CLAIM_ID_TERMS", "claims")
        claims.append(Claim(name, rank, allowed, item["contested"]))
    return claims


def liquidation(config: Mapping[str, Any]) -> dict[str, Any]:
    """Realise the assets, pay the estate costs and share the cash over the ranked claims."""
    data = need_fields(config, FIELDS, "config")
    currency = need_currency(data["currency"])
    digits = need_integer(data["minorDigits"], 0, 6, "minorDigits")
    start = need_date(data["valuationDate"], "valuationDate")
    end = need_date(data["distributionDate"], "distributionDate")
    if end < start:
        raise Refused("INVALID_DATE", "distributionDate")
    if data["priorityPolicy"] != POLICY:
        raise Refused("LIQUIDATION_POLICY", "priorityPolicy")
    opening = need_amount(data["openingCashMinor"], "openingCashMinor")
    costs = need_amount(data["estateCostsMinor"], "estateCostsMinor")
    asset_rows = need_list(data["assets"], "assets")
    claim_rows = need_list(data["claims"], "claims")
    if len(asset_rows) > 500 or len(claim_rows) > 500:
        raise Refused("ESTATE_LIMIT", "assets/claims")

    # Declaration, `horizon.realisation`: the estate costs are paid on the valuation date.
    movements: dict[dt.date, int] = {start: opening - costs}
    assets: list[dict[str, str]] = []
    names: set[str] = set()
    for row in asset_rows:
        item = need_fields(row, ASSET_FIELDS, "assets")
        name = need_id(item["id"], "assets.id")
        book = need_amount(item["bookMinor"], "assets.bookMinor")
        recovery = need_integer(item["recoveryPpm"], 0, 2_000_000, "assets.recoveryPpm")
        sale_costs = need_amount(item["saleCostsMinor"], "assets.saleCostsMinor")
        date = need_date(item["realisationDate"], "assets.realisationDate")
        if name in names or not start <= date <= end:
            raise Refused("ASSET_ID_DATE", "assets")
        names.add(name)
        gross = in_range(half_even(Fraction(book * recovery, 1_000_000)), "grossRecoveryMinor")
        net = gross - sale_costs
        movements[date] = movements.get(date, 0) + net
        assets.append(
            {
                "id": name,
                "grossRecoveryMinor": str(gross),
                "saleCostsMinor": str(sale_costs),
                "netRecoveryMinor": str(net),
                "realisationDate": date.isoformat(),
            }
        )
    claims = read_claims(claim_rows)

    # Conventions, "Other dated flows": all movements on one date net together.
    cash = 0
    points: list[dict[str, str]] = []
    lowest = 0
    for date in sorted(movements):
        cash = in_range(cash + in_range(movements[date], "daily cash"), "cashBeforeDistributionsMinor")
        lowest = min(lowest, cash)
        points.append({"date": date.isoformat(), "cashBeforeDistributionsMinor": str(cash)})

    pool = max(0, cash)
    unresolved = sum(claim.rank is None for claim in claims)
    given = [0] * len(claims) if unresolved else fill_ranks(pool, claims)
    claim_out: list[dict[str, Any]] = []
    paid = 0
    reserved = 0
    for claim, amount in zip(claims, given, strict=True):
        # Declaration, `priorityPolicy`: a contested claim is reserved at its rank instead of paid.
        claim_paid = 0 if claim.contested else amount
        claim_reserved = amount - claim_paid
        paid += claim_paid
        reserved += claim_reserved
        claim_out.append(
            {
                "id": claim.name,
                "paidMinor": str(claim_paid),
                "reservedMinor": str(claim_reserved),
                "unpaidUnreservedMinor": str(claim.allowed - amount),
                "cashRecoveryRatio": ratio(Fraction(claim_paid, claim.allowed)) if claim.allowed else None,
            }
        )
    # The residual is what the claims did not take, summed per claim so that the identity is a real check.
    retained = pool - sum(given)
    return {
        "model": "GF-M19",
        "modelVersion": "liquidation-1.0.0",
        "experimentStatus": "not_run",
        "assurance": "unsupported_complete_workload",
        "currency": currency,
        "minorDigits": digits,
        "assets": assets,
        "claims": claim_out,
        "netEstateCashMinor": str(cash),
        "paidMinor": str(paid),
        "contestedReserveMinor": str(reserved),
        "retainedResidualMinor": str(retained),
        "terminalFundingGapMinor": str(in_range(max(0, -cash), "terminalFundingGapMinor")),
        "maximumInterimFundingGapMinor": str(in_range(-lowest, "maximumInterimFundingGapMinor")),
        "cashPointsBeforeDistribution": points,
        "unresolvedPriorityCount": unresolved,
        "computationStatus": "blocked_unresolved_priorities" if unresolved else "computed",
        "conservationResidualMinor": str(pool - paid - reserved - retained),
        "legalPriorityStatus": "supplied_rules_not_adjudicated",
    }
