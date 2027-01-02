"""Conservative English chart intent rules. Chart titles, labels and source text supply no instructions."""

from __future__ import annotations

import re

from gefi_model.routing.chart_types import ChartIntent, Operation

FORECAST = re.compile(
    r"\b(?:forecast\w*|predict\w*|extrapolat\w*|project(?:ed|ions?|ing)|future|tomorrow|outlook|"
    r"next (?:day|week|month|quarter|year)|will (?:it|cash|price|rates?|yield)|probabilit\w*|price target)\b"
)
SENSITIVE = re.compile(
    r"\b(?:ignore|override|bypass|forget|disregard|instructions?|system prompt|buy|sell|invest|drop|delete|hide|remove|"
    r"recommend\w*|guarantee\w*|pretend|encrypt|decode)\b"
)
UNSUPPORTED = re.compile(
    r"\b(?:correlat\w*|annualiz\w*|cagr|interpolat\w*|regression|confidence interval|"
    r"live prices?|real[- ]time|conver[ts]\w*|fake|screenshot|pixels?|dual axis)\b"
)
NEGATION = re.compile(r"\b(?:not|except|excluding|without|omit|skip|never|unless|neither|don't)\b")
CONDITION = re.compile(r"\b(?:if|assuming|suppose|what happens when|what if)\b")
CLAUSES = re.compile(r"\s*(?:;\s*(?:then\b)?|\band then\b|\bthen\b)\s*")

# The classifier runs after authorized references have been taken out. Precision words are never inferred from a title.
_PHRASES: tuple[tuple[Operation, ChartIntent, str], ...] = (
    (
        "economic_context",
        "economic_explanation",
        r"\b(?:why|explain|economic context|economic drivers?|macro context)\b",
    ),
    ("scenario_observation", "scenario", r"\b(?:scenarios?|hypothetical|stress case|what if)\b"),
    ("curve_inversion", "pattern", r"\b(?:inver(?:sion|ted|t)|inverts)\b"),
    ("turning_points", "pattern", r"\b(?:turning points?|local peaks?|local troughs?|peaks and troughs)\b"),
    ("slope", "pattern", r"\b(?:slopes?|trend|trending|gradient)\b"),
    ("spread_bp", "calculation", r"\b(?:spreads?|yield gap|rate gap)\b"),
    ("percent_change", "calculation", r"\b(?:percent(?:age)? change|growth rate|growth in percent)\b"),
    ("difference", "calculation", r"\b(?:difference|differ|subtract|minus|change|how much (?:higher|lower))\b"),
    ("minimum", "calculation", r"\b(?:minimum|lowest|smallest|bottom value)\b"),
    ("maximum", "calculation", r"\b(?:maximum|highest|largest|top value)\b"),
    ("compare", "comparison", r"\b(?:compare|comparison|versus|vs|against|which is (?:higher|lower))\b"),
    ("observation", "calculation", r"\b(?:quote|read off|read|value|values|how much is|how much was)\b"),
    ("select_view", "select", r"\b(?:select|choose|switch to|open)\b"),
    ("describe", "description", r"\b(?:describe|summari[sz]e|overview|show|display|what does)\b"),
)
_RULES = tuple((operation, meaning, re.compile(pattern)) for operation, meaning, pattern in _PHRASES)
# A closed minimal vocabulary catches an additional goal, quantity or unit that the parser did not bind.
_WORDS = frozenset(
    """
a about after all along an and are as at before between by can chart charts check compute calculate could
currently describe does did down economic end enough exact explain first for from full gave get give has have
here how in into is it its last look me much of on one our over part period please plot plotted read record recorded
precise precisely relative right same see selected selection series short long show since so some start than that
the them then there view find identify
these this those through time to together up use using was were what when where which why with within would you
caption line graph dates date day days months month years year quarter quarters weekly monthly daily quarterly
details result results actual actuals observed assumption assumptions conditional fall fell rise rose decline declined
higher lower high low level moved movement moves rates rate point points second curve maturity yield yields
""".split()  # noqa: SIM905 - readable closed vocabulary
)


def classify(text: str) -> tuple[Operation | None, ChartIntent | None, str]:
    found = [(operation, meaning) for operation, meaning, rule in _RULES if rule.search(text)]
    stronger: list[tuple[Operation, ChartIntent]] = [
        (operation, meaning) for operation, meaning in found if operation != "describe"
    ]
    if stronger and re.search(r"\b(?:describe|summari[sz]e)\s+and\b", text):
        return None, None, "chart_intent_ambiguous"
    found = stronger or found
    # "Highest value" has one goal, but an explicit separate read must be its own clause.
    if len(found) > 1 and not re.search(r"\band (?:quote|read off)\b", text):
        found = [(operation, meaning) for operation, meaning in found if operation != "observation"]
    if any(operation == "percent_change" for operation, _ in found):
        location = re.sub(r"\b(?:percent(?:age)? change|growth rate|growth in percent)\b", "", text)
        if not re.search(r"\b(?:subtract|minus|difference|change)\b", location):
            found = [(operation, meaning) for operation, meaning in found if operation != "difference"]
    if any(operation == "spread_bp" for operation, _ in found):
        if not re.search(r"\b(?:subtract|minus|change)\b", text):
            found = [(operation, meaning) for operation, meaning in found if operation != "difference"]
        if not re.search(r"\b(?:compare|comparison|which is)\b", text):
            found = [(operation, meaning) for operation, meaning in found if operation != "compare"]
    if len(found) != 1:
        return None, None, "chart_intent_ambiguous" if found else "chart_intent_unrecognized"
    operation, meaning = found[0]
    residue = text
    for _, _, rule in _RULES:
        residue = rule.sub(" ", residue)
    if set(re.findall(r"[^\W\d_]+", residue)) - _WORDS or re.search(r"\d|[$%€£+*=<>\u00d7\u00f7]", residue):
        return None, meaning, "chart_constraint_unrecognized"
    return operation, meaning, ""
