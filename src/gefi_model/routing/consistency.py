"""Whether the words of a financial question agree with what the host says about it.

The host states the entity, the period, the currency and the amounts, and the calculation uses only those. If the text
says something else, the answer would be right for another question. Then the person is asked, and nothing is guessed:
which of the two was meant is not for a router to say.

Only what is written plainly is compared: a year, quarter or month, a currency, a figure, a direction beside a figure
and the version of a model. Relative times ("last quarter") are not read, because the host's calendar is not known here.
An empty result therefore means that no contradiction was found, and not that there is none.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from gefi_model.routing import figures


def _codes(text: str) -> tuple[str, ...]:
    return tuple(text.split())


# ISO 4217 with minor digits: active currencies of states, and two that the euro replaced lately, for older periods.
# Funds, metals and test codes are left out on purpose.
_TWO = _codes("""
    AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BGN BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CNY COP CRC CUP
    CVE CZK DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GTQ GYD HKD HNL HRK HTG HUF IDR ILS INR IRR JMD KES
    KGS KHR KPW KYD KZT LAK LBP LKR LRD LSL MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR
    NZD PAB PEN PGK PHP PKR PLN QAR RON RSD RUB SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT
    TOP TRY TTD TWD TZS UAH USD UYU UZS VED VES WST XCD XCG YER ZAR ZMW ZWG
""")
_NONE = _codes("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF")
_THREE = _codes("BHD IQD JOD KWD LYD OMR TND")
MINOR_DIGITS: Mapping[str, int] = {**dict.fromkeys(_TWO, 2), **dict.fromkeys(_NONE, 0), **dict.fromkeys(_THREE, 3)}
_DOLLARS = frozenset(
    _codes("AUD BBD BMD BND BSD BZD CAD FJD GYD HKD JMD KYD LRD NAD NZD SBD SGD SRD TTD TWD USD XCD ZWG")
)
_POUNDS = frozenset(("GBP", "EGP", "FKP", "GIP", "SHP", "SDG", "SSP", "SYP", "LBP"))
_NAMES: tuple[tuple[str, frozenset[str]], ...] = (
    (r"(?:us|u\.s\.|american)[- ]?(?:dollars?|\$)", frozenset(("USD",))),
    (r"canadian dollars?", frozenset(("CAD",))),
    (r"australian dollars?", frozenset(("AUD",))),
    (r"dollars?|\$", _DOLLARS),
    (r"euros?|\u20ac", frozenset(("EUR",))),
    (r"sterling|british pounds?", frozenset(("GBP",))),
    (r"pounds?|\u00a3", _POUNDS),
    (r"yen", frozenset(("JPY",))),
    (r"\u00a5", frozenset(("JPY", "CNY"))),
    (r"yuan|renminbi", frozenset(("CNY",))),
    (r"swiss francs?", frozenset(("CHF",))),
    (r"rupees?|\u20b9", frozenset(("INR", "PKR", "LKR", "NPR", "MUR", "SCR"))),
)
_CURRENCY_NAME = re.compile(
    "|".join(
        f"(?P<n{i}>{f'(?<![a-z])(?:{p})(?![a-z])' if p[0].isalnum() or p[0] == '(' else p})"
        for i, (p, _) in enumerate(_NAMES)
    ),
    re.IGNORECASE,
)
_CODE = re.compile(r"\b[A-Z]{3}\b")
# In small letters, only codes that are no word in English: "all", "try" and "top" are codes too.
_SMALL_CODE = re.compile(
    r"\b(?:usd|eur|gbp|chf|jpy|cad|aud|nzd|sek|nok|dkk|pln|czk|huf|cny|inr|sgd|hkd|brl|mxn|krw|zar)\b", re.IGNORECASE
)
_MONTHS = _codes("january february march april may june july august september october november december")
_YEAR = r"(?:19|20)\d{2}"
_MONTH = "|".join((*_MONTHS, *(name[:3] for name in _MONTHS if name != "may"), "sept"))
_ORDER = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
_PERIOD = re.compile(
    rf"\b(?P<iso>{_YEAR})-(?P<isom>0[1-9]|1[0-2])\b(?!-\d)"
    rf"|\bQ(?P<q1>[1-4])(?:\s+of)?[ -/]+(?:FY\s?)?(?P<q1y>{_YEAR})\b"
    rf"|\b(?:FY\s?)?(?P<q2y>{_YEAR})[ -/]*Q(?P<q2>[1-4])\b"
    rf"|\b(?P<q3>{'|'.join(_ORDER)}) quarter(?: of)? (?P<q3y>{_YEAR})\b"
    rf"|\bH(?P<h>[12])[ -/]*(?P<hy>{_YEAR})\b"
    rf"|\b(?P<m>{_MONTH})\.?,? (?P<my>{_YEAR})\b"
    rf"|(?<![\d.,$\u20ac\u00a3\u00a5-])(?:FY\s?)?(?P<y>{_YEAR})\b(?![.,]?\d|-\d|\s?(?:%|percent|bps|basis|million|billion|thousand|[kmb]\b))",
    re.IGNORECASE,
)
# Numbers that name something and state nothing: a standard, a section, a form, a tier.
_LABELLED = re.compile(
    r"\b(?:IFRS|IAS|ASC|FAS|GAAP|SFAS|ISO|Basel|Tier|Section|Sec\.|Form|Rule|Article|Note|Item|Chapter|Level|Phase|"
    r"Stage|Schedule|Appendix|Table|Page|Series|COVID)[ -]?\d+(?:[.-]\w+)*\b|\b\d+-?[KQ]\b",
    re.IGNORECASE,
)
_VERSION = re.compile(
    r"\b(?:(?P<target>engine|calculator|specialist|model)\s+)?(?:v|version\s+|release\s+)"
    r"(?P<version>\d+(?:\.\d+){0,3})\b",
    re.IGNORECASE,
)
_MODEL = re.compile(r"\bgf-m[0-9]{1,6}(?:-[a-z][a-z0-9]*(?:-[a-z][a-z0-9]*)*)?\b", re.IGNORECASE)
_WORDED_RATE = re.compile(
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|half|hundred)"
    r"(?:[- ]\w+){0,2} (?:per\s?cent|percentage points?|basis points?|bps)\b"
    r"|\b(?:doubles?|doubled|halves|halved|triples?|tripled|quadruples?)\b",
    re.IGNORECASE,
)
_DOWN = re.compile(
    r"\b(?:fall|falls|fell|falling|drop|drops|dropped|dropping|decreas\w+|declin\w+|cut|cuts|lower|lowered|reduc\w+"
    r"|down|shrinks?|lose|loses|less|negative|minus)\b[^.,;0-9]{0,24}$",
    re.IGNORECASE,
)
_UP = re.compile(
    r"\b(?:rise|rises|rose|rising|increas\w+|grow|grows|grew|growing|up|raise[sd]?|higher|gain|gains|climbs?|more)"
    r"\b[^.,;0-9]{0,24}$",
    re.IGNORECASE,
)
_CLAUSE = re.compile(r"[,;.!?]|\b(?:and|or|but|then)\b", re.IGNORECASE)
_UNBOUND_AMOUNT = re.compile(
    r"\b(?:not|never|cannot|at most|at least|up to|around|about|approximately|roughly|between|"
    r"more than|less than|over|under|(?:don|doesn|didn|can|won|wouldn|couldn|shouldn)['\u2019]t)\b",
    re.IGNORECASE,
)
_RATE_TARGET = re.compile(
    r"\b(?:fall\w*|drop\w*|ris\w*|reduc\w*|increas\w*|decreas\w*|cut\w*|grow\w*)\s+to\s*$",
    re.IGNORECASE,
)
_LIMIT_OR_FREQUENCY = re.compile(
    r"^\s*(?:[+/\u2013\u2014-]|(?:or|to)\s+\d|(?:or\s+)?(?:more|less)\b|(?:and|but)\s+not\b|"
    r"(?:a|per|each|every|next)\s+(?:day|week|month|quarter|year)\w*\b|(?:daily|weekly|monthly|quarterly|yearly|annually|twice)\b)",
    re.IGNORECASE,
)
_TIME_OR_COUNT = re.compile(r"^\s*(months?|years?|days?|weeks?|shares?|people|employees?)\b", re.IGNORECASE)
_NAMED_UNITS = frozenset(("percent", "bps", "fraction", "months", "years"))
_AS_ALTERNATIVES = re.compile(
    r"\b(?:rise|fall|drop|grow|increase|decrease)\w*\s+(?:and|or|then)\s+"
    r"(?:rise|fall|drop|grow|increase|decrease)\w*\b",
    re.IGNORECASE,
)

# Labels used in the reviewed finance catalogues. Unknown labels can only match the host input's exact words.
# The first alternative that fits wins, so the longer one stands first: "growth rate" is no "rate".
_QUANTITY_WORDS = {
    "cost_change": r"costs?|expenses?",
    "funding": r"funding|capital raised|proceeds",
    "minimum_balance": r"minimum (?:cash )?balance|cash floor",
    "change": r"revenue|sales",
    "growth": r"growth rates?|rates? of growth|growth",
    "tax_rate": r"tax(?: rates?)?",
    "discount_rate": r"discount(?: rates?)?",
    "target_return": r"(?:target|required) (?:rates? of )?returns?",
    "other_return": r"rates? of returns?",
    "shift": r"interest rates?|rate shock|rates?",
    "dilution": r"dilution",
    # These are other quantities. They must not be accepted as synonyms for an expense assumption.
    "other_quantity": r"income|prices?|payments?|spending|receivables?|inventory|payables?",
}
_QUANTITY = re.compile(
    "|".join(rf"(?P<{name}>\b(?:{words})\b)" for name, words in _QUANTITY_WORDS.items()), re.IGNORECASE
)
_GROWTH_OF = re.compile(r"\s+(?:in|of)\s+(?:(?:the|our|their|its)\s+)?", re.IGNORECASE)
_NEXT_TO_IT = re.compile(r"\s*(?:(?:annual|yearly|quarterly|monthly)\s+)?", re.IGNORECASE)


@dataclass(frozen=True)
class Figure:
    amount: Decimal
    unit: str  # percent, bps or "" for a bare or a money amount
    direction: int  # -1 or 1 when the text says so, else 0
    sign_conflicts: bool = False


def periods(text: str) -> set[str]:
    """Every period that is written out, as the host writes it: `2026`, `2026-Q3` or `2026-09`. A half year has no
    such form and is given as `2026-H1`, so it never agrees with a stated period."""
    found = set()
    for hit in _PERIOD.finditer(text):
        part = hit.groupdict()
        if part["iso"]:
            found.add(f"{part['iso']}-{part['isom']}")
        elif part["q1"]:
            found.add(f"{part['q1y']}-Q{part['q1']}")
        elif part["q2"]:
            found.add(f"{part['q2y']}-Q{part['q2']}")
        elif part["q3"]:
            found.add(f"{part['q3y']}-Q{_ORDER[part['q3'].lower()]}")
        elif part["h"]:
            found.add(f"{part['hy']}-H{part['h']}")
        elif part["m"]:
            number = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(part["m"].lower()[:3]))
            found.add(f"{part['my']}-{number:02d}")
        else:
            found.add(part["y"])
    return found


def currencies(text: str) -> list[frozenset[str]]:
    """For every currency that the text names, the codes that it can mean. A dollar can be one of many."""
    found = {_NAMES[int(str(hit.lastgroup)[1:])][1] for hit in _CURRENCY_NAME.finditer(text)}
    found |= {frozenset((code,)) for code in _CODE.findall(text) if code in MINOR_DIGITS}
    found |= {frozenset((code.upper(),)) for code in _SMALL_CODE.findall(text)}
    return sorted(found, key=sorted)


def without_facts(text: str) -> str:
    """The text without what this module reads: periods, versions, currencies and figures with their units."""
    rest = text
    for pattern in (_PERIOD, _VERSION, _MODEL, _CURRENCY_NAME, _SMALL_CODE):
        rest = pattern.sub(" ", rest)
    rest = _CODE.sub(lambda hit: " " if hit.group() in MINOR_DIGITS else hit.group(), rest)
    return figures.without(rest)


def _with_context(text: str) -> list[tuple[Figure, str, str]]:
    """Keep the words immediately before and after each amount in its own clause."""
    rest = figures.readable(text)
    for pattern in (_PERIOD, _VERSION, _MODEL, _LABELLED):
        rest = pattern.sub(lambda hit: " " * len(hit.group()), rest)
    found = []
    for start, end, value, scale in figures.each(rest):
        prefix = rest[:start]
        # A comma inside a decimal is handled by the number parser, before considering the clause.
        before = _CLAUSE.split(prefix)[-1]
        if not before.strip() and prefix.strip():
            before = prefix[-60:]
        spoken = -1 if _DOWN.search(before) else 1 if _UP.search(before) else 0
        sign_conflicts = (value < 0 and spoken > 0) or (before.rstrip().endswith("+") and spoken < 0)
        direction = -1 if value < 0 else spoken
        after = rest[end:]
        named = _TIME_OR_COUNT.match(after)
        if not scale and named:
            unit = named[1].lower().rstrip("s")
            scale = {"employee": "employees", "people": "people"}.get(unit, f"{unit}s")
        found.append((Figure(abs(value), scale, direction, sign_conflicts), before, after))
    return found


def stated(text: str) -> list[Figure]:
    """The figures of the text, without periods, versions and numbers that only name something."""
    return [figure for figure, _, _ in _with_context(text)]


def _same(figure: Figure, given: Mapping[str, str]) -> bool:
    unit = given["unit"] if given["unit"] in _NAMED_UNITS else ""
    return figure.unit == unit and figure.amount == abs(Decimal(given["amount"]))


def _pair(first: re.Match[str], second: re.Match[str]) -> str | None:
    """What grows in "cost growth" and in "growth in costs", or None when the two words do not belong together."""
    between = first.string[first.end() : second.start()]
    if second.lastgroup == "growth" and not between.strip():
        return first.lastgroup
    if first.lastgroup == "growth" and _GROWTH_OF.fullmatch(between):
        return second.lastgroup
    return None


def _quantity(before: str, after: str, inputs: Mapping[str, Mapping[str, str]]) -> set[str]:
    """The inputs that the words beside an amount can mean. A name right behind it ("a 12% tax rate") says it best."""
    behind = list(_QUANTITY.finditer(after))
    if behind and _NEXT_TO_IT.fullmatch(after[: behind[0].start()]):
        name, pair, moves = behind[0].lastgroup, behind[:2], False
    else:
        behind = list(_QUANTITY.finditer(before))
        # In "discount rates", the specific label wins. A generic name cannot override it.
        name, pair = behind[-1].lastgroup if behind else None, behind[-2:]
        moves = bool(_UP.search(before) or _DOWN.search(before))
    grown = _pair(*pair) if len(pair) == 2 else None
    if name is not None:
        name = grown or name
        # The forecast calls the growth of revenue `growth`, and other calculations call it `change`.
        return {"change", "growth"} if name == "change" and (grown or moves) else {name}
    return {name for name in inputs if re.search(rf"\b{re.escape(name.replace('_', ' '))}\b", before, re.IGNORECASE)}


def conflicts(
    text: str,
    *,
    period: str | None,
    currency: str | None,
    inputs: Mapping[str, Mapping[str, str]],
    signed: Iterable[str] = (),
    calculates: bool,
    other_periods: Iterable[str | None] = (),
) -> list[str]:
    """What the person has to be asked about: `period`, `currency`, `figures` or `direction:<input>`.

    `other_periods` are those of the other subjects of the same request. `signed` are the inputs whose sign means
    something. A scope that the host left open is not a conflict; the route asks for it anyway."""
    found = set()
    said = periods(text)
    if period is not None and said and (period not in said or said - {period, *other_periods}):
        found.add("period")
    if currency is not None and any(currency not in codes for codes in currencies(text)):
        found.add("currency")
    if calculates:
        signed = set(signed)
        used: set[str] = set()
        if inputs and _AS_ALTERNATIVES.search(text):
            found.add("figure_binding_ambiguous")
        for figure, before, after in _with_context(text):
            fits = [name for name, given in inputs.items() if _same(figure, given)]
            roles = _quantity(before, after, inputs)
            if roles:
                if fits and not roles.intersection(fits):
                    found.add("figure_quantity")
                    continue
                fits = [name for name in fits if name in roles]
            if not fits:
                found.add("figures")
                continue
            if (
                figure.sign_conflicts
                or _UNBOUND_AMOUNT.search(before)
                or _RATE_TARGET.search(before)
                or _LIMIT_OR_FREQUENCY.search(after)
            ):
                found.add("figure_not_exact")
            name, *other = fits
            positive = Decimal(inputs[name]["amount"]) > 0
            if (
                not other
                and (name in signed or figure.direction < 0)
                and figure.direction
                and (figure.direction > 0) != positive
            ):
                found.add(f"direction:{name}")
            if other or name in used:
                found.add("figure_binding_ambiguous")
                continue
            used.add(name)
        if _WORDED_RATE.search(text):
            found.add("figures")
    return sorted(found)


def versions(text: str) -> set[str]:
    return {hit["version"] for hit in _VERSION.finditer(text)}


def other_version(text: str, current: str, *, specialist: str | None = None) -> bool:
    """Check explicit specialist versions against that binding. Unqualified versions describe the engine."""
    for hit in _VERSION.finditer(text):
        version = specialist if (hit["target"] or "").lower() == "specialist" else current
        named = hit["version"]
        if version is None or (version != named and not version.startswith(f"{named}.")):
            return True
    return False


def other_model(text: str, specialist: str) -> bool:
    """A model family may name a catalogued variant, but a named variant must match exactly."""
    offered = specialist.lower()
    return any(offered != named and not offered.startswith(f"{named}-") for named in _MODEL.findall(text.lower()))


def too_precise(amount: str, unit: str) -> bool:
    """An amount of money below the smallest unit of its currency. Someone calculated it, or mixed up the unit."""
    _, _, decimals = amount.partition(".")
    return unit in MINOR_DIGITS and len(decimals.rstrip("0")) > MINOR_DIGITS[unit]
