"""Column sums on paper, in major units and exact decimals. A baseline that needs no model of a company at all.

The reference and the product both know what a month or an invoice is. This file knows only plus and minus, so an error
of understanding that the other two share would still show. Every step runs in a decimal context that refuses to round.
"""

from __future__ import annotations

import tempfile
from decimal import Context, Decimal, Inexact, InvalidOperation, Rounded
from fractions import Fraction
from pathlib import Path
from typing import Any

from ..canonical import digest, load
from . import reference
from .runner import CASES, FILES, at, call, stage

EXACT = Context(prec=60, traps=[Inexact, Rounded, InvalidOperation])


def sheets() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = load(CASES / "arithmetic.v1.json")["sheets"]
    return out


def major(minor: str, digits: int) -> Decimal:
    return EXACT.scaleb(EXACT.create_decimal(minor), -digits)


def paper(sheet: dict[str, Any]) -> list[str]:
    """Whether the paper adds up, before anything is compared with it."""
    out = []
    for item in sheet["sums"]:
        total = Decimal(0)
        for line in item["lines"]:
            total = EXACT.add(total, EXACT.create_decimal(line))
        if total != Decimal(item["total"]):
            out.append(f"sum:{item['field']}")
    unit = Fraction(1, 10 ** sheet["digits"])
    for written, base, top, bottom in sheet["rounded"]:
        units, exact = Fraction(written) / unit, Fraction(base) * Fraction(top) / Fraction(bottom) / unit
        gap = abs(units - exact)
        if units.denominator != 1 or gap > Fraction(1, 2) or (gap == Fraction(1, 2) and units % 2):
            out.append(f"rounding:{written}")
    return out


def compare(sheet: dict[str, Any], answer: dict[str, Any]) -> list[dict[str, str]]:
    """Every total against the reported minor units, with the exact difference."""
    if "value" not in answer:
        return [{"field": "$", "expected": "a value", "found": str(answer.get("error")), "difference": "undefined"}]
    out = []
    for item in sheet["sums"]:
        found = at(answer["value"], item["field"])
        if not isinstance(found, str):
            out.append(
                {"field": item["field"], "expected": item["total"], "found": "absent", "difference": "undefined"}
            )
            continue
        value = major(found, sheet["digits"])
        if value != Decimal(item["total"]):
            gap = EXACT.subtract(value, Decimal(item["total"]))
            out.append({"field": item["field"], "expected": item["total"], "found": str(value), "difference": str(gap)})
    return out


def run(product: Path | None = None) -> dict[str, Any]:
    held = sheets()
    requests = [{"op": s["operation"], "input": s["input"]} for s in held]
    answers = {"reference": [reference.answer(r["op"], r["input"]) for r in requests]}
    if product is not None:
        with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
            for name in FILES:
                answers[name] = call(name, stage(product, Path(scratch), name), requests)
    rows = [
        {
            "sheet_id": sheet["sheet_id"],
            "paper": paper(sheet),
            "differences": {name: compare(sheet, given[i]) for name, given in answers.items()},
        }
        for i, sheet in enumerate(held)
    ]
    bad = any(r["paper"] or any(r["differences"].values()) for r in rows)
    return {
        "schema": "gefi.model.arithmetic-run.v1",
        "sheets_digest": digest(held),
        "compared": sorted(answers),
        "sums": sum(len(s["sums"]) for s in held),
        "rows": rows,
        "state": "failed" if bad else "passed",
    }
