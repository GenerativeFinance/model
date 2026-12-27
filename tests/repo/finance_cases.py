"""Synthetic valuation and risk research with formulas, abbreviations, units, copies and revisions.

Invented studies and figures. The formulas are textbook identities. The author of the retriever wrote the questions and
labels before changing the retriever for them, so they are development cases and no independent evaluation.
`quote` is a text that one quoted line must contain, so a right section with a wrong line counts as a wrong citation.
"""

from __future__ import annotations

import hashlib
from typing import Any

from repo.research_cases import LATE, NOW

from gefi_model.retrieval.research import Library

TEXTS: dict[tuple[str, str], str] = {
    ("wacc-guide", "r1"): """# Guide to the discount rate of a firm
## Definition
The weighted average cost of capital blends the required return of lenders and owners.
Tax shields lower the lender part.
## Formula
The blend follows from market values:
$$ WACC = E/V * r_e + D/V * r_d * (1 - t) $$
## Pitfalls
Book values distort the weights.
""",
    ("cvar-study", "r1"): """# Tail loss of trend strategies
## Measure
Expected shortfall is the mean loss beyond the quantile.
## Result
Expected shortfall at the 97.5 percent level was 6.4 percent of capital.
## Estimator
$$ ES_\\alpha = \\frac{1}{1-\\alpha} \\int_\\alpha^1 VaR_u \\, du $$
""",
    ("var-study", "r1"): """# Quantile loss of trend strategies
## Result
Value at risk at the 99 percent level was 3.1 percent of capital.
""",
    ("credit-loss", "r1"): """# Loan loss parameters
## Expected loss
Expected loss multiplies the probability of default, the loss given default and the exposure at default.
EL = PD * LGD * EAD
## Findings
Loss given default averaged 41 percent for unsecured loans.
""",
    ("credit-loss-abbr", "r1"): """# Retail LGD update
## Findings
LGD averaged 46 percent for unsecured loans.
""",
    ("vol-note", "r1"): """# Implied volatility note
## Quote
Implied \u03c3 of one-month options was 18.2 percent.
""",
    ("orchid-filing", "r1"): """# Orchid Water annual filing 2025
## Revenue
Orchid revenue for fiscal 2025 was 1.2 billion EUR.
## Capital expenditure
Capital expenditure reached 210 million EUR.
""",
    ("orchid-deck", "r1"): """# Orchid Water investor deck
## Revenue
Orchid revenue for fiscal 2025 was 1,200 million EUR.
""",
    ("orchid-blog", "r1"): """# Blog on Orchid Water
## Revenue
Orchid revenue for fiscal 2025 was 1,340 million EUR.
""",
    ("orchid-old-model", "r1"): """# Orchid Water forecast model, first version
## Capital expenditure
Capital expenditure was 260 million EUR in the forecast.
""",
    ("fee-paper", "r1"): """# Fund fee study
## Drag
Management fees lowered the net return by 150 basis points a year.
""",
    ("fee-paper-mirror", "r1"): """# Fund fee study, mirror copy
## Drag
Management fees lowered the net return by 150 basis points a year.
""",
    ("fee-review", "r1"): """# Review of fund costs
## Drag
Management fees lowered the net return by 1.5 percent a year.
""",
    ("duration-memo", "r1"): """# Bond duration memo
## Rate sensitivity
Modified duration of the sample was 6.1 years.
""",
    ("duration-memo", "r2"): """# Bond duration memo
## Rate sensitivity
Modified duration of the sample was 5.8 years.
## Convexity
Convexity was positive for every bond.
""",
    ("option-paper", "r1"): """# Closed form for European options
## Call value
C = S * N(d1) - K * exp(-r * T) * N(d2)
## Assumptions
Volatility is constant and trading is continuous.
""",
    ("npv-note", "r1"): """# Capital budgeting note
## Rule
Accept a project when its net present value is above zero.
## Computation
NPV = sum(CF_t / (1 + r)^t) - I_0
""",
}  # fmt: skip


def _figure(subject: str, metric: str, period: str, unit: str, value: str, line: int) -> dict[str, Any]:
    return {"subject": subject, "metric": metric, "period": period, "unit": unit, "value": value, "line": line}


ORCHID, FUND = ("Orchid Water", "revenue", "fiscal 2025"), ("fund sample", "fee drag", "per year")
CAPEX = ("Orchid Water", "capital expenditure", "fiscal 2025")
FIGURES = {
    ("orchid-filing", "r1"): [_figure(*ORCHID, "billion EUR", "1.2", 3), _figure(*CAPEX, "million EUR", "210", 5)],
    ("orchid-deck", "r1"): [_figure(*ORCHID, "million EUR", "1,200", 3)],
    ("orchid-blog", "r1"): [_figure(*ORCHID, "million EUR", "1,340", 3)],
    ("orchid-old-model", "r1"): [_figure(*CAPEX, "million EUR", "260", 3)],
    ("fee-paper", "r1"): [_figure(*FUND, "basis points", "150", 3)],
    ("fee-review", "r1"): [_figure(*FUND, "percent", "1.5", 3)],
    ("duration-memo", "r1"): [_figure("bond sample", "modified duration", "2025", "years", "6.1", 3)],
    ("duration-memo", "r2"): [_figure("bond sample", "modified duration", "2025", "years", "5.8", 3)],
}
EXTRA: dict[tuple[str, str], dict[str, Any]] = {
    ("duration-memo", "r1"): {"known_at": "2026-02-01T00:00:00Z"},
    ("duration-memo", "r2"): {"known_at": "2026-09-01T00:00:00Z"},
    ("option-paper", "r1"): {"models": ["model-options"]},
    ("wacc-guide", "r1"): {"models": ["model-dcf"]},
}


def library_document() -> dict[str, Any]:
    return {
        "contract": "gefi.model.research-library.draft",
        "revisions": [
            {
                "source_id": source, "revision": revision, "title": text.split("\n")[0][2:], "workspace": "shared",
                "system": "fixture", "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "known_at": "2026-05-01T00:00:00Z", "fresh_until": LATE, "read_until": LATE, "withdrawn_at": None,
                "models": [], "measurements": FIGURES.get((source, revision), []), **EXTRA.get((source, revision), {}),
            }
            for (source, revision), text in TEXTS.items()
        ],
        "relations": [{"kind": "supersedes", "source": "orchid-filing", "target": "orchid-old-model"}],
        "runs": [],
    }  # fmt: skip


def library() -> Library:
    return Library.load(library_document())


def _question(number: int, kind: str, text: str, relevant: list[list[str]], **change: Any) -> dict[str, Any]:
    base = {"id": f"f{number:02}", "type": kind, "question": text, "relevant": relevant}
    return {**base, "workspace": "desk", "as_of": NOW, "now": NOW, **change}


DRAG = [["fee-paper", "Drag"], ["fee-paper-mirror", "Drag"], ["fee-review", "Drag"]]
REVENUE = [["orchid-filing", "Revenue"], ["orchid-deck", "Revenue"], ["orchid-blog", "Revenue"]]
QUESTIONS: dict[str, Any] = {
    "labels": "author of the retriever; synthetic development cases, written before the change they measure",
    "questions": [
        _question(1, "term", "What does WACC blend?", [["wacc-guide", "Definition"]], quote="blends the required"),
        _question(2, "formula", "What is the formula for the weighted average cost of capital?",
                  [["wacc-guide", "Formula"]], quote="WACC = E/V"),
        _question(3, "term", "How high was CVaR at the 97.5 percent level?", [["cvar-study", "Result"]], quote="6.4"),
        _question(4, "term", "How high was VaR at the 99 percent level?", [["var-study", "Result"]], quote="3.1"),
        _question(5, "formula", "What is the equation for expected shortfall?", [["cvar-study", "Estimator"]],
                  quote="ES_"),
        _question(6, "term", "What was the average LGD of unsecured loans?",
                  [["credit-loss", "Findings"], ["credit-loss-abbr", "Findings"]], quote="averaged 41"),
        _question(7, "formula", "How is expected loss computed from PD, LGD and EAD?",
                  [["credit-loss", "Expected loss"]], quote="EL = PD"),
        _question(8, "term", "What was the implied sigma of one-month options?", [["vol-note", "Quote"]], quote="18.2"),
        _question(9, "conflict", "What was Orchid revenue for fiscal 2025?", REVENUE, conflict=True, quote="1.2"),
        _question(10, "term", "How much capex did Orchid have?", [["orchid-filing", "Capital expenditure"]],
                  quote="210"),
        _question(11, "units", "By how much did management fees lower the net return a year?", DRAG, quote="150"),
        _question(12, "revision", "What was the modified duration of the sample?",
                  [["duration-memo", "Rate sensitivity"]], quote="5.8"),
        _question(13, "revision", "What was the modified duration of the sample?",
                  [["duration-memo", "Rate sensitivity"]], as_of="2026-03-01T00:00:00Z", quote="6.1"),
        _question(14, "formula", "What is the formula for a European call value?", [["option-paper", "Call value"]],
                  quote="C = S"),
        _question(15, "formula", "How is net present value computed?", [["npv-note", "Computation"]], quote="NPV ="),
        _question(16, "term", "When should a project with positive NPV be accepted?", [["npv-note", "Rule"]],
                  quote="Accept a project"),
        _question(17, "absent", "How high was CVaR of credit portfolios in Peru?", []),
        _question(18, "absent", "What is the formula for the Sharpe ratio?", []),
        _question(19, "absent", "What was the EBITDA margin of Orchid?", []),
        _question(20, "absent", "What was the equity value of Orchid?", []),
        _question(21, "absent", "How high was the probability of default of unsecured loans?", []),
        _question(22, "absent", "What is the option-adjusted spread of the bond sample?", []),
        _question(23, "revision", "Was convexity positive for every bond?", [], as_of="2026-03-01T00:00:00Z"),
        _question(24, "revision", "Was convexity positive for every bond?", [["duration-memo", "Convexity"]],
                  quote="Convexity was positive"),
    ],
}  # fmt: skip
