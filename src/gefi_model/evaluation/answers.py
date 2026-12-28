"""Typed answers: what a question asks for, what a subject answered, and what one comparison of the two found.

A question declares its form: the type of the answer and, for an amount, its currency, scale and period. An answer
states its own type. Both are JSON without floats. Two answers are the same only when their canonical bytes are the
same, so `true` is not 1, "1" is not 1 and "1.50" is not "1.5". A form can allow one kind of equal value, and then it
says so.

Nothing is converted. An answer of the wrong type is wrong and is counted apart from a wrong value, because the two need
different repairs.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from gefi_model.errors import GefiModelError

from .canonical import EvalError, canonical_bytes, identical

Json = dict[str, Any]
RULE = "gefi.model.typed-answers.v1"

ABSTAINED = {"type": "abstain"}
# What an answer of each type holds next to `type`.
_HOLDS = {
    "integer": {"value"},
    "boolean": {"value"},
    "text": {"value"},
    "choice": {"value"},
    "date": {"value"},
    "decimal": {"value"},
    "json": {"value"},
    "amount": {"minor", "currency", "minor_digits", "period"},
    "abstain": set(),
}
# What a form states next to `type`. `equal` is the only door to two spellings of one value.
_STATES = {
    "choice": {"of"},
    "decimal": {"equal"},
    "amount": {"currency", "minor_digits", "period"},
}
_WHOLE = re.compile(r"0|-?[1-9][0-9]*")
_DECIMAL = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_LONGEST = 1000

# One task ends in exactly one of these.
OUTCOMES = (
    "right",
    "wrong_value",
    "wrong_type",
    "wrong_currency",
    "wrong_scale",
    "wrong_period",
    "malformed",
    "missing",
    "abstained_rightly",
    "abstained_wrongly",
    "answered_the_undecidable",
)
GOOD = frozenset({"right", "abstained_rightly"})


def _day(value: Any) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and len(value) <= _LONGEST and pattern.fullmatch(value) is not None


def _period(value: Any) -> bool:
    """A flow has a first day and the day after its last. A balance has one day: `as_of`. Neither is None."""
    if value is None:
        return True
    if not isinstance(value, dict):
        return False
    if set(value) == {"as_of"}:
        return _day(value["as_of"])
    whole = set(value) == {"start", "end_exclusive"} and _day(value["start"]) and _day(value["end_exclusive"])
    return whole and value["start"] < value["end_exclusive"]


def _digits(value: Any) -> bool:
    return type(value) is int and 0 <= value <= 9


def problem(answer: Any) -> str | None:
    """Why this is no typed answer at all, or None."""
    if not isinstance(answer, dict) or not isinstance(answer.get("type"), str) or answer["type"] not in _HOLDS:
        return "type_unknown"
    try:
        canonical_bytes(answer)
    except GefiModelError:
        return "not_canonical"  # a float, among others
    kind = answer["type"]
    if set(answer) - {"type"} != _HOLDS[kind]:
        return "fields"
    if kind == "amount":
        good = (
            _matches(_WHOLE, answer["minor"])
            and _matches(_CURRENCY, answer["currency"])
            and _digits(answer["minor_digits"])
            and _period(answer["period"])
        )
        return None if good else "value"
    held = answer.get("value")
    good = {
        "integer": type(held) is int,
        "boolean": type(held) is bool,
        "text": isinstance(held, str),
        "choice": isinstance(held, str),
        "date": _day(held),
        "decimal": _matches(_DECIMAL, held),
    }.get(kind, True)
    return None if good else "value"


def check_form(form: Any) -> None:
    """What a question asks for. Everything that decides between right and wrong has to stand in it."""
    kind = form.get("type") if isinstance(form, dict) else None
    if not isinstance(kind, str) or kind not in _HOLDS or kind == "abstain":
        raise EvalError("answer_form", "type")
    if set(form) - {"type"} != _STATES.get(kind, set()):
        raise EvalError("answer_form", "fields")
    if kind == "choice":
        options = form["of"]
        good = isinstance(options, list) and len(options) > 1 and all(isinstance(o, str) and o for o in options)
        good = good and len(set(options)) == len(options)
    elif kind == "decimal":
        good = form["equal"] in ("exact", "value")
    elif kind == "amount":
        good = _matches(_CURRENCY, form["currency"]) and _digits(form["minor_digits"]) and _period(form["period"])
    else:
        good = True
    if not good:
        raise EvalError("answer_form", kind)


def check_expected(form: Any, answer: Any) -> None:
    """The right answer has to fit its own question, or nobody could ever be right."""
    check_form(form)
    if why := problem(answer):
        raise EvalError("expected_answer", why)
    if answer["type"] != "abstain" and (why := _misfit(form, answer)):
        raise EvalError("expected_answer", why)


def _misfit(form: Json, answer: Json) -> str | None:
    """Where an answer breaks the form of its question."""
    if answer["type"] != form["type"]:
        return "wrong_type"
    if form["type"] == "choice" and answer["value"] not in form["of"]:
        return "wrong_type"
    if form["type"] == "amount":
        for field, name in (("currency", "currency"), ("minor_digits", "scale"), ("period", "period")):
            if not identical(answer[field], form[field]):
                return f"wrong_{name}"
    return None


def receive(answer: Any) -> Json:
    """An answer as it is kept. What is no typed answer stays in the count as malformed, without its content."""
    why = problem(answer)
    return {"type": "malformed", "why": why} if why else answer


def judge(form: Json, expected: Json, given: Json | None) -> str:
    """One of OUTCOMES. `given` is None when the subject gave nothing for this task."""
    undecidable = expected["type"] == "abstain"
    if given is None:
        return "missing"
    if problem(given):
        return "malformed"
    if given["type"] == "abstain":
        return "abstained_rightly" if undecidable else "abstained_wrongly"
    if undecidable:
        return "answered_the_undecidable"
    if why := _misfit(form, given):
        return why
    if identical(given, expected):
        return "right"
    if form.get("equal") == "value" and Decimal(given["value"]) == Decimal(expected["value"]):
        return "right"
    return "wrong_value"


def totals(outcomes: Iterable[str]) -> dict[str, int]:
    """Every outcome with its count, also those that did not occur."""
    seen = Counter(outcomes)
    if unknown := set(seen) - set(OUTCOMES):
        raise EvalError("outcome_unknown", sorted(unknown)[0])
    return {name: seen[name] for name in OUTCOMES}
