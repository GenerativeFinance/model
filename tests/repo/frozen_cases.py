"""A second synthetic set, written after the retriever was frozen and scored once before any further change.

The same author wrote it, so it shows overfitting to the other two sets and is still no independent evaluation. The
first run found 13 of 14 sections (z04 missed) and one false support (z15: a formula was asked for and the source has
none). z15 was then repaired, so from here on this is a development set like the others.
"""

from __future__ import annotations

import hashlib
from typing import Any

from repo.research_cases import LATE, NOW

from gefi_model.retrieval.research import Library

TEXTS = {
    "buyout-returns": """# Returns of small buyouts
## Outcome
The internal rate of return of the sample was 19.5 percent over five years.
MOIC reached 2.3 times.
## Leverage
Debt covered 55 percent of the purchase price.
""",
    "bond-pricing": """# Pricing coupon bonds
## Relation
P = sum(c / (1 + y)^t) + F / (1 + y)^n
## Reading
The yield to maturity y equates the price with the promised payments.
""",
    "spread-paper": """# Callable bond spreads
## Level
The option-adjusted spread averaged 85 basis points across the sample.
""",
    "spread-reply": """# Reply on callable bond spreads
## Level
OAS averaged 0.85 percent across the sample.
""",
    "beta-paper": """# Estimating beta
## Model
E_i = r_f + \u03b2 * (E_m - r_f)
## Result
The capital asset pricing model explained 31 percent of the cross-section.
""",
    "marlin-report": """# Marlin Foods interim report
## Margin
EBITDA margin rose to 14.2 percent in the half year.
## Outlook
Management expects higher input costs.
""",
    "marlin-notes": """# Analyst notes on Marlin Foods
## Margin
We put the EBITDA margin at 12.9 percent in the half year.
""",
    "storage-study": """# Gas storage valuation
## Method
A lattice values the right to inject and withdraw gas.
## Limits
The lattice ignores transport constraints.
""",
    "fund-letter": """# Letter of a property fund
## Value
Net asset value per unit fell 4 percent in the quarter.
""",
    "vol-study": """# Volatility clustering study
## Finding
Large moves were followed by large moves in 27 of 30 markets.
## Recursion
v_t = w + a * e_(t-1)^2 + b * v_(t-1)
""",
}


def _m(subject: str, metric: str, period: str, unit: str, value: str, line: int) -> dict[str, Any]:
    return {"subject": subject, "metric": metric, "period": period, "unit": unit, "value": value, "line": line}


FIGURES = {
    "spread-paper": [_m("callable bond sample", "spread", "sample", "basis points", "85", 3)],
    "spread-reply": [_m("callable bond sample", "spread", "sample", "percent", "0.85", 3)],
    "marlin-report": [_m("Marlin Foods", "margin", "half year", "percent", "14.2", 3)],
    "marlin-notes": [_m("Marlin Foods", "margin", "half year", "percent", "12.9", 3)],
}


def library() -> Library:
    rows = [
        {
            "source_id": source, "revision": "r1", "title": text.split("\n")[0][2:], "workspace": "shared",
            "system": "fixture", "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "known_at": "2026-05-01T00:00:00Z", "fresh_until": LATE, "read_until": LATE, "withdrawn_at": None,
            "models": [], "measurements": FIGURES.get(source, []),
        }
        for source, text in TEXTS.items()
    ]  # fmt: skip
    return Library.load({"contract": "gefi.model.research-library.draft", "revisions": rows})


def _q(number: int, kind: str, text: str, relevant: list[list[str]], **change: Any) -> dict[str, Any]:
    base = {"id": f"z{number:02}", "type": kind, "question": text, "relevant": relevant}
    return {**base, "workspace": "desk", "as_of": NOW, "now": NOW, **change}


SPREAD = [["spread-paper", "Level"], ["spread-reply", "Level"]]
QUESTIONS: dict[str, Any] = {
    "labels": "author of the retriever; synthetic, scored once on frozen code before z15 was repaired",
    "questions": [
        _q(1, "term", "What IRR did small buyouts earn over five years?",
           [["buyout-returns", "Outcome"]], quote="19.5"),
        _q(2, "term", "How high was the multiple on invested capital of small buyouts?",
           [["buyout-returns", "Outcome"]], quote="2.3"),
        _q(3, "formula", "What is the formula for the price of a coupon bond?", [["bond-pricing", "Relation"]],
           quote="P = sum"),
        _q(4, "term", "What does YTM equate?", [["bond-pricing", "Reading"]], quote="equates"),
        _q(5, "units", "What was the average OAS across the callable bond sample?", SPREAD, quote="85"),
        _q(6, "formula", "What is the equation of the CAPM?", [["beta-paper", "Model"]], quote="E_i ="),
        _q(7, "term", "How much of the cross-section did the CAPM explain?", [["beta-paper", "Result"]], quote="31"),
        _q(8, "conflict", "What was the EBITDA margin of Marlin in the half year?",
           [["marlin-report", "Margin"], ["marlin-notes", "Margin"]], conflict=True, quote="14.2"),
        _q(9, "fact", "What does the lattice for gas storage ignore?", [["storage-study", "Limits"]],
           quote="transport constraints"),
        _q(10, "term", "How much did the NAV per unit of the property fund fall?", [["fund-letter", "Value"]],
           quote="4 percent"),
        _q(11, "formula", "How is volatility computed in the clustering study?", [["vol-study", "Recursion"]],
           quote="v_t ="),
        _q(12, "fact", "In how many markets were large moves followed by large moves?", [["vol-study", "Finding"]],
           quote="27 of 30"),
        _q(13, "absent", "How high was the EBIT margin of Marlin in the half year?", []),
        _q(14, "absent", "What was the ROIC of small buyouts?", []),
        _q(15, "absent", "What is the formula for gas storage value?", []),
        _q(16, "absent", "How high was the NPV of the gas storage?", []),
        _q(17, "absent", "How much did Marlin pay for the acquisition of Quill?", []),
        _q(18, "absent", "What is the value at risk of the property fund?", []),
    ],
}  # fmt: skip
