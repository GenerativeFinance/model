"""Numbers in text that a model wrote.

`invented` compares them with the sources that the model names. A figure counts as quoted only when it stands there in
the same form, with the same sign, unit and scale: 5 is not -5, 5% is not 5 and 1.2 million is not 1.2. A model that
rewrites a correct figure is therefore refused too. That a sentence uses a quoted figure wrongly, such as "fell" for
"rose", cannot be found this way. A person has to read it.

The list of number words is made by hand and never complete. It catches the usual ones and proves nothing.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from decimal import Decimal

WORDS = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen"
    r"|(?:twen|thir|for|fif|six|seven|eigh|nine)ty|hundreds?|thousands?|(?:m|b|tr)illions?|dozens?|half|halves|quarters?"
    r"|thirds?|(?:four|fif|six|seven|eigh|nin|ten)ths?|(?:two|three|four|five|six|seven|eight|nine|ten|hundred)fold|nil"
    r"|qu(?:adr|int)upl(?:e[ds]?|ing)|double[ds]?|doubling|twice|triple[ds]?|tripling|per\s?cent|percentage|bps|basis\s+points?)\b",
    re.IGNORECASE,
)
# A Roman numeral counts only before a unit: IV is also an implied volatility, and a tier or a treaty has a number.
ROMAN = re.compile(
    r"\b(?:[VXLCDM]|[IVXLCDM]{2,})(?=\s+(?:per\s?cent|days?|weeks?|months?|quarters?|years?|times|(?:m|b)illion)\b|\s?%)"
)
_SCALE = (
    r"percent|per cent|percentage points?|basis points?|bps|bp|thousand|million|billion|trillion|bn|mn|tn|[kmbx%\u2030]"
)
_NUMBER = re.compile(
    rf"(?P<open>\()?(?P<sign>[-+]\s?)?(?P<money>[$\u20ac\u00a3\u00a5]|\b[A-Z]{{3}}\s)?\s?(?P<sign2>[-+])?"
    rf"(?P<digits>\d+(?:[.,]\d+)*)\s?(?P<scale>(?i:{_SCALE})(?![A-Za-z]))?(?P<close>\s?\))?"
)
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-")


_TIMES = {
    **dict.fromkeys(("thousand", "k"), 10**3),
    **dict.fromkeys(("million", "mn", "m"), 10**6),
    **dict.fromkeys(("billion", "bn", "b"), 10**9),
    **dict.fromkeys(("trillion", "tn"), 10**12),
}
_PERCENT = ("percent", "per cent", "percentage point", "percentage points", "%")
_BPS = ("basis point", "basis points", "bps", "bp")
_GROUPED = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


def _seen(text: str) -> str:
    """Without the characters that nobody sees, such as a zero-width space. They would split a word in two."""
    return "".join(char for char in text if unicodedata.category(char) != "Cf")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", _seen(text)).translate(_DASHES)


def readable(text: str) -> str:
    """The text as a person reads it: one plain space between words, ordinary letters, nothing invisible. Text that was
    copied from a page or a document often differs from what was typed, and a rule must not miss "do not" for it.
    A fraction such as one half keeps its sign, because written out it would be another number."""
    usual = (c if unicodedata.category(c) == "No" else unicodedata.normalize("NFKC", c) for c in _seen(text))
    return " ".join("".join(usual).split())


def _sign(hit: re.Match[str], plain: str) -> str:
    # A hyphen inside a word or a date joins two parts: 2026-12, Q3-2026, COVID-19.
    joins = hit["sign"] and hit.start("sign") > 0 and plain[hit.start("sign") - 1].isalnum()
    minus = "-" in ("" if joins else hit["sign"] or "") or "-" in (hit["sign2"] or "")
    return "-" if minus or (hit["open"] and hit["close"]) else ""


def each(plain: str) -> Iterator[tuple[int, int, Decimal, str]]:
    """Positions and values in text already normalized by `readable`. Keep rates and scales distinct."""
    plain = plain.translate(_DASHES)
    for hit in _NUMBER.finditer(plain):
        scale = " ".join((hit["scale"] or "").lower().split())
        if scale in ("percentage point", "percentage points"):
            unit = "percentage_points"
        elif scale in _PERCENT:
            unit = "percent"
        elif scale in _BPS:
            unit = "bps"
        else:
            unit = {"x": "multiple", "‰": "per_mille"}.get(scale, "")
        digits = hit["digits"].replace(",", "") if _GROUPED.fullmatch(hit["digits"]) else None
        # A spelling with two readings, such as `12,5`, agrees with no amount, so it is given as one that none can be.
        # A long literal cannot equal an accepted host amount. Bound it before Decimal arithmetic as well.
        value = (
            Decimal(_sign(hit, plain) + digits) * _TIMES.get(scale, 1)
            if digits and len(digits) <= 27
            else Decimal("-Infinity")
        )
        yield hit.start("digits"), hit.end(), value, unit


def without(text: str) -> str:
    """The text without its figures and their units."""
    return _NUMBER.sub(" ", _plain(text))


def amounts(text: str) -> set[Decimal]:
    """The figures as plain numbers: `$1,200` is 1200 and `1.2 million` is 1200000.

    A percentage or basis points give nothing, because the bare number would have lost its unit. Nor does a spelling
    with two readings, such as `1.200,5` or `12,5`."""
    found, plain = set(), _plain(text)
    for hit in _NUMBER.finditer(plain):
        times = _TIMES.get((hit["scale"] or "").lower(), 0 if hit["scale"] else 1)
        if times and _GROUPED.fullmatch(hit["digits"]):
            found.add(Decimal(_sign(hit, plain) + hit["digits"].replace(",", "")) * times)
    return found


def numbers(text: str) -> set[str]:
    """Every figure as written, in one spelling: sign, currency, digits, scale. `(5)` is a negative number."""
    found = set()
    plain = _plain(text)
    for hit in _NUMBER.finditer(plain):
        sign = _sign(hit, plain)
        money = (hit["money"] or "").strip().upper()
        found.add(f"{sign}{money}{hit['digits']}{(hit['scale'] or '').lower().replace(' ', '')}")
    # A numeral that is not made of digits, such as a Roman one or a fraction, is a figure as well.
    found |= {char for char in text if char.isnumeric() and not char.isdecimal()}
    return found


def number_words(text: str) -> set[str]:
    plain = _plain(text)
    words = {" ".join(hit.group().lower().split()) for hit in WORDS.finditer(plain)}
    return words | set(ROMAN.findall(plain))


def states_figure(text: str) -> bool:
    return bool(numbers(text) or number_words(text))


def invented(text: str, sources: Iterable[str]) -> bool:
    """True if the text holds a figure or a number word that none of these sources holds in the same form."""
    known = list(sources)
    figures = set().union(*map(numbers, known))
    words = set().union(*map(number_words, known))
    return bool(numbers(text) - figures or number_words(text) - words)
