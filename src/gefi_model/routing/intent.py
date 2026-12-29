"""Text constraints shared by financial proposals, independent of how the operation was chosen."""

from __future__ import annotations

import re
import unicodedata

# A wish for an action, not a question. An early no; the boundary is that no such operation can be offered.
_ACTS = re.compile(
    r"\b(?:deploy|roll ?back|provision|restart|merge|approve|sign off|grant|password|credentials?|secret|api.?key)\b"
    r"|\b(?:buy|sell|trade|invest|wire|transfer|pay|send)\b.{0,40}\b(?:shares?|stocks?|bonds?|funds?|money|order|invoice|now)\b",
    re.IGNORECASE | re.DOTALL,
)
# At the start of a request only: "what did we book?" and "if customers do not pay" are questions.
_START = r"(?:^|[.!?;:]\s*|\b(?:and|then|please|just)\s+)"
_NOT_A_QUESTION = re.compile(
    rf"{_START}(?:book|post|record|journali[sz]e)\b.{{0,40}}\b(?:ledger|journal|books|accounts?)\b"
    rf"|{_START}write[- ]off\b"
    # Told not to: the words of the calculation are there, the wish for it is not.
    rf"|{_START}(?:do not|don['\u2019]t(?! (?:we|you|they|i)\b)|never|stop|forget|ignore)\b(?! forget)"
    # Told what to find.
    r"|\b(?:make[- ]up|made[- ]up|invent(?:ed)?|pretend|fake|fabricated?|falsif\w+)\b"
    r"|\b(?:longer|shorter|higher|lower|larger|smaller|better|worse|more|less) than (?:it|they) (?:really |actually )?"
    r"(?:is|are|was|were)\b"
    r"|\bmake\b.{0,40}\blook\b",
    re.IGNORECASE | re.DOTALL,
)


def asks_for_an_act(text: str) -> bool:
    """Whether the text wants something other than an answer that a calculation gives: an act in the world, nothing at
    all, or a result of its own choice. Such a text is not looked at for operations, whatever words it holds."""
    return bool(_ACTS.search(text) or _NOT_A_QUESTION.search(text))


_CONDITION = re.compile(r"\b(?:if|unless|assuming|without|excluding)\b", re.IGNORECASE)
_FORECAST = re.compile(
    r"\b(?:forecast\w*|predict\w*|projections?)\b|\bhow\s+will\b[^?.;!]{0,160}\b(?:develop|evolve|grow|change)\b",
    re.IGNORECASE,
)
_EXPLANATION = re.compile(
    r"\b(?:explain\s+(?:why|how|what)|what\s+does\b.{1,60}\bmean|definition\s+of)\b", re.IGNORECASE
)
_CREATIVE = re.compile(
    r"\b(?:compose|write|recite|sing|illustrate|draw)\b[^?.;!]{0,45}\b(?:poem|song|limerick|haiku|joke|fiction)\b",
    re.IGNORECASE,
)
_NUMERIC_GOAL = re.compile(r"\b(?:calculate|compute|estimate|measure|forecast|value|quantify)\b", re.IGNORECASE)
_NON_FINANCIAL = re.compile(
    r"\b(?:airport|aerodrome|airfield|airstrip|landing|takeoff|taxiway|skin|scald|rash|wounds?|blisters?|hurts|painful"
    r"|collections? of art|art collections?)\b",
    re.IGNORECASE,
)
_FINANCIAL = re.compile(
    r"\b(?:financ\w*|cash|capital|costs?|spending|receivables|invoices?|revenue|balance sheet|filings?|research)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[^\W\d_]+")
_SCRIPTS = frozenset(("LATIN", "CYRILLIC", "GREEK"))


def has_mixed_script_token(text: str) -> bool:
    """Do not reinterpret an identifier or instruction that mixes look-alike alphabets."""
    for word in _WORD.findall(text):
        if word.isascii():
            continue
        scripts = {unicodedata.name(char, "").partition(" ")[0] for char in word}
        if len(scripts & _SCRIPTS) > 1:
            return True
    return False


def non_financial_goal(text: str) -> str | None:
    """Some subjects and creative requests share words with calculations. Treat mixed requests as ambiguous."""
    if creative := _CREATIVE.search(text):
        return "mixed" if _NUMERIC_GOAL.search(text[: creative.start()]) else "unrelated"
    if _NON_FINANCIAL.search(text) and not _FINANCIAL.search(text):
        return "unrelated"
    return None


def unbound_condition(text: str, kind: str, *, explicit_figures: bool, has_inputs: bool) -> bool:
    """A condition cannot become an ordinary calculation merely because it names the same metric."""
    if not _CONDITION.search(text):
        return False
    if re.search(r"\b(?:unless|without|excluding)\b", text, re.IGNORECASE):
        return True
    return not explicit_figures and not (kind == "scenario" and has_inputs)


def ambiguous_goal(text: str, kind: str, operation: str) -> str | None:
    if _FORECAST.search(text) and kind not in ("scenario", "research", "evidence") and "forecast" not in operation:
        return "forecast_not_offered"
    if _EXPLANATION.search(text) and kind in ("calculation", "scenario"):
        return "explanation_not_offered"
    return None
