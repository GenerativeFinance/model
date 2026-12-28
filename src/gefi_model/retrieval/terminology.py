"""Financial words that mean the same, symbols, formulas and units, for research retrieval (#38).

`CONCEPTS` holds only names for exactly one thing. Expected shortfall and value at risk are both tail measures and are
not the same, so they are two entries. Close is not equal: a wrong synonym here would become false support.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache

CONCEPTS: dict[str, tuple[str, ...]] = {
    "wacc": ("wacc", "weighted average cost of capital"),
    "dcf": ("dcf", "discounted cash flow", "discounted cash flows"),
    "npv": ("npv", "net present value"),
    "irr": ("irr", "internal rate of return"),
    "moic": ("moic", "multiple on invested capital"),
    "capex": ("capex", "capital expenditure", "capital expenditures"),
    "opex": ("opex", "operating expenditure", "operating expenditures"),
    "cogs": ("cogs", "cost of goods sold"),
    "ebitda": ("ebitda", "earnings before interest taxes depreciation and amortization"),
    "ebit": ("ebit", "earnings before interest and taxes"),
    "fcf": ("fcf", "free cash flow", "free cash flows"),
    "eps": ("eps", "earnings per share"),
    "roe": ("roe", "return on equity"),
    "roic": ("roic", "return on invested capital"),
    "nav": ("nav", "net asset value"),
    "lbo": ("lbo", "leveraged buyout", "leveraged buyouts"),
    "mbo": ("mbo", "management buyout"),
    "ibr": ("ibr", "incremental borrowing rate"),
    "expectedshortfall": ("cvar", "expected shortfall", "conditional value at risk", "average value at risk"),
    "valueatrisk": ("var", "value at risk"),
    "probabilityofdefault": ("pd", "probability of default", "default probability"),
    "lossgivendefault": ("lgd", "loss given default"),
    "exposureatdefault": ("ead", "exposure at default"),
    "cva": ("cva", "credit valuation adjustment"),
    "cds": ("cds", "credit default swap", "credit default swaps"),
    "oas": ("oas", "option adjusted spread"),
    "ytm": ("ytm", "yield to maturity"),
    "capm": ("capm", "capital asset pricing model"),
    "gbm": ("gbm", "geometric brownian motion"),
    "basispoint": ("bp", "bps", "basis point", "basis points"),
    "mbs": ("mbs", "mortgage backed security", "mortgage backed securities"),
    "enterprisevalue": ("enterprise value",),
    "equityvalue": ("equity value",),
}
GREEK = {
    "\u03b1": "alpha",
    "\u03b2": "beta",
    "\u03b3": "gamma",
    "\u03b4": "delta",
    "\u03b5": "epsilon",
    "\u03b8": "theta",
    "\u03ba": "kappa",
    "\u03bb": "lambda",
    "\u03bc": "mu",
    "\u03bd": "nu",
    "\u03c0": "pi",
    "\u03c1": "rho",
    "\u03c3": "sigma",
    "\u03c4": "tau",
    "\u03c6": "phi",
    "\u03c9": "omega",
    "\u0393": "gamma",
    "\u0394": "delta",
    "\u0398": "theta",
    "\u039b": "lambda",
    "\u03a3": "sigma",
    "\u03a6": "phi",
    "\u03a9": "omega",
}
_BY_NAME = {name: concept for concept, names in CONCEPTS.items() for name in names}
# The longest name first, so that conditional value at risk is not read as value at risk.
_NAMES = re.compile(
    r"\b(?:" + "|".join(n.replace(" ", r"[\s-]+") for n in sorted(_BY_NAME, key=lambda n: (-len(n), n))) + r")\b"
)
_MARK = "concept"


FILLER = {"much", "many", "have", "had", "has", "high", "low", "big", "large", "get", "got"}
"""Words of a question about an amount. A source states the amount and does not repeat them."""


def greek(text: str) -> str:
    return "".join(f" {GREEK[c]} " if c in GREEK else c for c in text)


def concepts(text: str) -> list[str]:
    """The tokens of all financial names in the text, each time they occur."""
    return [_mark(re.sub(r"[\s-]+", " ", m)) for m in _NAMES.findall(text.lower())]


def read(text: str) -> str:
    """Lower case, with Greek letters as words and each known name as one token."""
    return _NAMES.sub(lambda m: f" {_mark(re.sub(r'[\s-]+', ' ', m[0]))} ", greek(text).lower())


@lru_cache(maxsize=4096)
def _mark(name: str) -> str:
    return _MARK + _BY_NAME[name]


def is_concept(word: str) -> bool:
    return word.startswith(_MARK) and word.removeprefix(_MARK) in CONCEPTS


# -- formulas ----------------------------------------------------------------------------------------------------------

ASKS_FORMULA = re.compile(
    r"\b(?:formulas?|formulae|equations?|closed[ -]form|mathematically|derivation"
    r"|how (?:is|are|do you|does one|to) .{0,80}?\b(?:comput|calculat|defin|estimat|deriv)\w*)\b",
    re.IGNORECASE,
)
NAMES_FORMULA = re.compile(r"\b(?:formulas?|formulae|equations?|closed[ -]form)\b", re.IGNORECASE)
FORMULA_WORDS = re.compile(
    r"\b(?:formulas?|formulae|equations?|closed[ -]form|mathematically|derivation|comput(?:e|ed|es|ing)"
    r"|calculat(?:e|ed|es|ing)|defined?|estimat(?:e|ed|ing)|derived?)\b",
    re.IGNORECASE,
)
ASKS_AMOUNT = re.compile(r"\bhow (?:high|low|much|many|large|big)\b", re.IGNORECASE)
_EQUATION = re.compile(r"^[^.?!]{1,60}?(?<![<>=!])=(?!=)\s*\S")
_MATH = re.compile(r"[\^/*]|\s[+-]\s|\\[a-zA-Z]+|\w\(")


def formula_lines(text: str) -> list[int]:
    """Offsets of lines that hold a formula: display math, or an equation with an operator. Prose with `=` is none."""
    out, inside = [], False
    for number, line in enumerate(text.split("\n")):
        plain = line.strip()
        marks = plain.count("$$")
        if inside or marks:
            if plain.strip("$ "):
                out.append(number)
            inside ^= marks % 2 == 1
        elif _EQUATION.match(plain) and _MATH.search(plain):
            out.append(number)
    return out


def states_amount(text: str) -> bool:
    """A figure in the prose below the heading. Digits inside a formula or a heading give no amount."""
    skip = set(formula_lines(text))
    lines = (x for n, x in enumerate(text.split("\n")) if n not in skip and not x.startswith("#"))
    return any(re.search(r"\d", x) for x in lines)


# -- units -------------------------------------------------------------------------------------------------------------

_SCALE = {"thousand": 3, "million": 6, "billion": 9, "trillion": 12}


def common_unit(value: str, unit: str) -> tuple[str, str]:
    """The same amount in the base unit: `1.2 billion EUR` is `1200000000 EUR`, `150 basis points` is `1.5 percent`.

    Only exact changes of scale. Currencies and periods are never converted, because that needs a rate or a rule.
    """
    words = unit.lower().split()
    try:
        amount = Decimal(value.replace(",", ""))
    except InvalidOperation:
        return value, unit
    if words and words[0] in _SCALE:
        amount, unit = amount.scaleb(_SCALE[words[0]]), unit.split(maxsplit=1)[1] if len(words) > 1 else ""
    elif words in (["bp"], ["bps"], ["basis", "point"], ["basis", "points"]):
        amount, unit = amount.scaleb(-2), "percent"
    elif unit.strip() == "%":
        unit = "percent"
    return format(amount.normalize(), "f"), unit
