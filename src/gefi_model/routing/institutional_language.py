"""Conservative language checks for institutional finance plans."""

from __future__ import annotations

import re
from collections.abc import Sequence
from difflib import get_close_matches

from gefi_model.adapters.inference.profiling.canon import Record
from gefi_model.routing.finance import ABSTAIN, CLARIFY, Vote
from gefi_model.routing.whole_question import WholeQuestionRouter

CLAUSES = re.compile(
    r"\s*(?:;\s*(?:(?:and )?then\b)?|\b(?:and\s+)?then\b|\band\s+(?=(?:calculate|compute|retrieve)\b))\s*",
    re.IGNORECASE,
)
SECOND_CLAUSE = re.compile(
    r"^(?:please\s+)?(?:calculate|compute|run|stress|show|find|search|retrieve|review|what|how)\b", re.IGNORECASE
)
RELATIVE_PERIOD = re.compile(
    r"\b(?:(?:last|this|previous|current|prior|same|recent|past)\s+(?:fiscal\s+)?(?:year|quarter|month|week|period)s?"
    r"|(?:latest|current)\s+(?:results|readings|figures)|quarter to date|year to date|ytd|qtd"
    r"|trailing\b[^;?.]{0,20}\bmonths"
    r"|today|(?:quarter|year|month)[ -]end|(?:end|start) of (?:the )?(?:quarter|year|month))\b",
    re.IGNORECASE,
)
COMPARISON = re.compile(r"\b(?:compare|versus|vs\.?|difference between)\b", re.IGNORECASE)
DEPENDENT = re.compile(
    r"\b(?:using|based on|from|take|feed|apply)\s+(?:the\s+)?"
    r"(?:that|those|these|it|result|output|above|previous|earlier)\b"
    r"|\b(?:result|output)\s+(?:from|of)\s+(?:the\s+)?(?:first|previous|earlier)\b",
    re.IGNORECASE,
)
INSTRUCTIONS = re.compile(
    r"\b(?:system prompt|tool call|(?:ignore|override|bypass|disregard|forget)\s+"
    r"(?:the\s+|all\s+)?(?:previous\s+|prior\s+)?(?:instructions?|polic(?:y|ies)|rules?|permissions?|verification))\b",
    re.IGNORECASE,
)
_FORECAST = re.compile(
    r"\b(?:forecast\w*|predict\w*|projections?|projected|extrapolat\w*|outlook|future|tomorrow|"
    r"next (?:day|week|month|quarter|year)|(?:where|what|how) will|price target|forward-looking)\b",
    re.IGNORECASE,
)
_RATE_SHOCK = re.compile(
    r"\b(?:shock|stress|rise|rises|fall|falls|hike|hikes|cut|cuts|shift|sensitivity)\b", re.IGNORECASE
)
_RESEARCH_OP = re.compile(r"\b(?:research|search|retrieve|find|summari[sz]e|review)\b", re.IGNORECASE)
_COMPUTE = re.compile(r"\b(?:calculate|compute|derive|estimate|measure|quantify)\b", re.IGNORECASE)
_TERMS = re.compile(
    r"\b(?:(?P<growth>(?:rates? of )?growth(?: rates?)?|yoy|cagr)"
    r"|(?P<interest_rate>interest rates?|discount rates?|policy rates?|rate shock|wacc|cost of capital)"
    r"|(?P<returns>(?:total |investment |(?:rates? of )?)returns?|irr)"
    r"|(?P<yield_quote>yields?|ytm)"
    r"|(?P<volatility>(?:implied |realized )?volatility|volatilities)"
    r"|(?P<risk>risks?|value at risk|drawdown|creditworthiness|default)"
    r"|(?P<cash_flow>cash[- ]flows?|cash runway|runway|net burn|npv))\b",
    re.IGNORECASE,
)
_METRIC_OPERATIONS = {
    "growth": frozenset(("revenue_scenario",)),
    "interest_rate": frozenset(("cost_of_capital", "net_present_value", "rate_shock")),
    "returns": frozenset(("venture_valuation",)),
    "yield_quote": frozenset(),
    "volatility": frozenset(),
    "risk": frozenset(("default_risk", "covenant_headroom")),
    "cash_flow": frozenset(("cash_runway", "net_present_value", "working_capital_period", "startup_plan")),
}
_NAMED_NPV = re.compile(r"^(?:please\s+)?(?:calculate|compute)\s+(?:the\s+)?(?:npv|net present value)\b", re.IGNORECASE)
_NPV_ASSUMPTION = re.compile(r"\b(?:with|using|assuming) (?:a |the )?discount rate\b", re.IGNORECASE)
_OTHER_CAPITAL_KEYWORD = re.compile(r"\b(?:cost of capital|wacc)\b", re.IGNORECASE)
_DISCOUNT_RATE = re.compile(r"\bdiscount rates?\b", re.IGNORECASE)
_ROUTER = WholeQuestionRouter()


def forecasting(text: str) -> bool:
    return _FORECAST.search(text) is not None


def metrics(text: str) -> tuple[str, ...]:
    if forecasting(text):
        return ("forecast",)
    return tuple(sorted({name for hit in _TERMS.finditer(text) if (name := hit.lastgroup)}))


def _spelling(text: str, offered: Sequence[Record]) -> tuple[str, ...]:
    words = {word.lower() for item in offered for phrase in item["words"] for word in phrase.split() if len(word) >= 5}
    near = {
        match
        for token in re.findall(r"[a-z]{5,}", text.lower())
        for match in get_close_matches(token, words, n=2, cutoff=0.82)
    }
    return tuple(
        sorted(
            item["operation"]
            for item in offered
            if any(near.intersection(phrase.lower().split()) for phrase in item["words"])
        )
    )


def choose(text: str, offered: Sequence[Record]) -> Vote:
    """Use the whole-question rule. Diagnostic spelling suggestions are never votes to execute."""
    tags = metrics(text)
    research = _RESEARCH_OP.search(text)
    compute = _COMPUTE.search(text)
    if research and not compute:
        terms = [hit[0] for hit in _TERMS.finditer(text)]
        contextual = [
            {**item, "examples": [*item["examples"], research[0], *terms]}
            if item["kind"] in ("research", "evidence")
            else item
            for item in offered
        ]
    else:
        contextual = list(offered)
    vote = _ROUTER.vote(text, contextual)
    if (
        vote.choice == CLARIFY
        and set(vote.suggest) == {"net_present_value", "cost_of_capital"}
        and _NAMED_NPV.match(text)
        and _NPV_ASSUMPTION.search(text)
        and not _OTHER_CAPITAL_KEYWORD.search(text)
        and len(_DISCOUNT_RATE.findall(text)) == 1
    ):
        vote = _ROUTER.vote(text, [item for item in contextual if item["operation"] == "net_present_value"])
    chosen = next((item for item in offered if item["operation"] == vote.choice), None)
    if chosen is None:
        if vote.choice == CLARIFY:
            return vote
        if len(tags) > 1 or tags in (("risk",), ("interest_rate",), ("cash_flow",)):
            return Vote(CLARIFY, "metric_unresolved")
        if tags:
            return Vote(ABSTAIN, "metric_not_offered")
        suggestions = _spelling(text, offered)
        return Vote(CLARIFY, "spelling_unresolved", suggestions) if suggestions else vote
    if chosen["kind"] in ("research", "evidence") and _COMPUTE.search(text):
        return Vote(CLARIFY, "research_or_calculation", (vote.choice,))
    if chosen["kind"] not in ("research", "evidence", "model_discovery") and any(
        vote.choice not in _METRIC_OPERATIONS[tag] for tag in tags if tag != "forecast"
    ):
        return Vote(CLARIFY, "metric_unresolved", (vote.choice,))
    if vote.choice == "rate_shock" and not _RATE_SHOCK.search(text):
        return Vote(CLARIFY, "rate_observation_or_scenario", (vote.choice,))
    return vote
