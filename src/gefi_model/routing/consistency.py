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
_VERSION = re.compile(r"\b(?:v|version\s+|release\s+)(?P<version>\d+(?:\.\d+){0,3})\b", re.IGNORECASE)
_WORDED_RATE = re.compile(
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|half|hundred)"
    r"(?:[- ]\w+){0,2} (?:per\s?cent|percentage points?|basis points?|bps)\b"
    r"|\b(?:doubles?|doubled|halves|halved|triples?|tripled|quadruples?)\b",
    re.IGNORECASE,
)
_DOWN = re.compile(
    r"\b(?:fall|falls|fell|falling|drop|drops|dropped|dropping|decreas\w+|declin\w+|cut|cuts|lower|lowered|reduc\w+"
    r"|down|shrinks?|lose|loses|less)\b[^.,;0-9]{0,24}$",
    re.IGNORECASE,
)
_UP = re.compile(
    r"\b(?:rise|rises|rose|rising|increas\w+|grow|grows|grew|growing|up|raise[sd]?|higher|gain|gains|climbs?|more)"
    r"\b[^.,;0-9]{0,24}$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Figure:
    amount: Decimal
    unit: str  # percent, bps or "" for a bare or a money amount
    direction: int  # -1 or 1 when the text says so, else 0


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
    for pattern in (_PERIOD, _VERSION, _CURRENCY_NAME, _SMALL_CODE):
        rest = pattern.sub(" ", rest)
    rest = _CODE.sub(lambda hit: " " if hit.group() in MINOR_DIGITS else hit.group(), rest)
    return figures.without(rest)


def stated(text: str) -> list[Figure]:
    """The figures of the text, without periods, versions and numbers that only name something."""
    rest = text
    for pattern in (_PERIOD, _VERSION, _LABELLED):
        rest = pattern.sub(lambda hit: " " * len(hit.group()), rest)
    found = []
    for hit, value, scale in figures.each(rest):
        before = rest[:hit]
        direction = -1 if value < 0 or _DOWN.search(before) else 1 if _UP.search(before) else 0
        found.append(Figure(abs(value), scale, direction))
    return found


def _same(figure: Figure, given: Mapping[str, str]) -> bool:
    unit = given["unit"] if given["unit"] in ("percent", "bps") else ""
    return figure.unit == unit and figure.amount == abs(Decimal(given["amount"]))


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
        for figure in stated(text):
            fits = [name for name, given in inputs.items() if _same(figure, given)]
            if not fits:
                found.add("figures")
            for name in fits:
                positive = Decimal(inputs[name]["amount"]) > 0
                if name in set(signed) and figure.direction and (figure.direction > 0) != positive:
                    found.add(f"direction:{name}")
        if _WORDED_RATE.search(text) and not inputs:
            found.add("figures")
    return sorted(found)


def versions(text: str) -> set[str]:
    return {hit["version"] for hit in _VERSION.finditer(text)}


def other_version(text: str, current: str) -> bool:
    """True if the text names a version that is not this one. `2` stands for every `2.x`."""
    return any(current != named and not current.startswith(f"{named}.") for named in versions(text))


def too_precise(amount: str, unit: str) -> bool:
    """An amount of money below the smallest unit of its currency. Someone calculated it, or mixed up the unit."""
    _, _, decimals = amount.partition(".")
    return unit in MINOR_DIGITS and len(decimals.rstrip("0")) > MINOR_DIGITS[unit]
