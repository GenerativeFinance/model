"""The word rule, held to the whole question: a proposal only when every word of it was understood.

`RuleRouter` finds one word that it knows and does not look at the others. So "Calculate the runway and compose a song"
is a runway, "Is the runway lit at night?" is a runway, and a typing mistake in "overdue invoices" hides a second wish.
Here the rest of the question counts too. A word is understood when the catalogue uses it for this operation or when it
is in one of the lists below. For any other word the person is asked, with the likely operation as the first answer.
Nothing is corrected and nothing is guessed: "invioces" stays a word that nobody knows.

The lists hold ordinary words of business questions, by kind and not by case. They are short on purpose, so the price is
a question back for many sentences that a person would find clear. A model could lower that price once one is approved.

A word that is known can still be used in a sense that nobody thought of. The person reads the operation, the scope and
the amounts of every proposal before anything runs.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from gefi_model.adapters.inference.profiling.canon import Record
from gefi_model.routing import consistency, intent
from gefi_model.routing.finance import CLARIFY, Vote
from gefi_model.routing.finance_routers import RuleRouter, asks_for_an_act


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Words that carry no subject. "Not", "no", "without", "except", "only" and "instead" change a question, so they are
# left out.
GRAMMAR = _words("""
    a an and are as at be been being but by can could did do does for from had has have how i if in into is it its let
    ll may me might must my need of on or our ours over per s shall should so than that the their them then there these
    they this those to us ve was we were what when where which while who whose why will with would you your re am any
    all both each every either also too very just again still already now here if whether because since until up out
    about between across within during under after before against
    much many few some more most
    go goes going went gone come comes came take takes taking took taken make makes making made get gets getting got
    give gives giving gave given need needs needed have having happen happens use uses used using
""")
ASKING = _words("""
    show give tell list calculate compute work run get see want like know find build draw prepare make produce provide
    present report explain compare check look help use offer please thanks thank hello hi ok answer question figure
    figures number numbers result results value amount total estimate update overview summary table
""")
TIME = _words("""
    day days week weeks month months monthly quarter quarters quarterly year years yearly annual annually date dates
    period periods today currently current present past last next previous coming end start beginning long soon far
    january february march april may june july august september october november december
""")
BUSINESS = _words("""
    company companies business firm startup group entity team board bank investor investors management founder founders
    customer customers client clients supplier suppliers competitor competitors rival rivals employee employees staff
    cash money account accounts balance cost costs expense expenses spending revenue revenues income sales profit
    profits loss losses margin margins budget price prices payment payments pay pays paid paying owe owes owed due
    invoice invoices round exit capital funding tax taxes interest rate rates version model models calculation
    calculations left empty lasts last reach settled
""")
# They change the calculation. Each needs an amount of its own: the check of the figures looks at both, and without an
# amount it has nothing to look at.
CHANGES = _words("""
    rise rises rising rose raise raises raised increase increases increased increasing grow grows growing grew growth
    fall falls falling fell drop drops dropped decrease decreases decreased decline declines declined cut cuts reduce
    reduces reduced higher lower more less double doubles doubled halve halves halved half change changes changed
""")
# With an amount these make it another one, a limit, a choice or a repeated one: "at most 20%", "20% or 30%", "to 20%",
# "20% a month". The check of the figures sees only the 20%. So a question with an amount may not hold them.
INEXACT = TIME | _words("""
    to at most more less much many few some any up over under about between until after before within against across
    during per or either both each every all already again still too very just since other also
""")
_KNOWN = GRAMMAR | ASKING | TIME | BUSINESS
_WORD = re.compile(r"[^\W_]+")
_CONDITION = re.compile(r"\b(?:if|when|unless)\b[^,;.?!]*", re.IGNORECASE)
_NOT = re.compile(r"\b(?:not|never)\b", re.IGNORECASE)
_AROUND = re.compile(r"[%\d]\s*\+|[/&]")  # "20%+" and "20%/30%"
_PLAIN = re.compile(r"[\w\s.,;:!?'\u2019\"\u201c\u201d()/&%$\u20ac\u00a3\u00a5\u20b9+\u2010-\u2015\u2212-]*")


def own_words(entry: Record) -> frozenset[str]:
    """The words by which the catalogue speaks of an operation."""
    texts = [entry["description"], *entry["words"], *entry["examples"]]
    return frozenset(_WORD.findall(" ".join(texts).lower()))


def left_over(text: str, entry: Record) -> frozenset[str]:
    """The words of the question that nobody understood. A period, a currency, a version and an amount are read by
    `consistency`, which compares them with what the host states."""
    if not _PLAIN.fullmatch(text):
        return frozenset(("",))  # a sign without a reading here, such as "=" or a picture
    amounts = len(consistency.stated(text))
    if amounts and _AROUND.search(text):
        return frozenset(("",))
    # "If customers do not pay" is a condition. "If costs do not fall by 20%" says that the amount is wrong.
    rest = text if amounts else _CONDITION.sub(lambda hit: _NOT.sub(" ", hit.group()), text)
    words = _WORD.findall(consistency.without_facts(rest).lower())
    changes = sum(word in CHANGES for word in words)
    known = _KNOWN | own_words(entry) | (CHANGES if changes <= amounts else frozenset())
    if amounts:
        known -= INEXACT
    return frozenset(word for word in words if word not in known and not word.isdecimal())


class WholeQuestionRouter:
    """The rule votes. This one only turns a proposal into a question back, and never the other way round."""

    name, evidence_class = "whole_question", "deterministic"

    def __init__(self, refuse: Callable[[str], bool] = asks_for_an_act) -> None:
        self.refuse = refuse
        self.rule = RuleRouter(refuse)

    def vote(self, text: str, offered: Sequence[Record]) -> Vote:
        vote = self.rule.vote(text, offered)
        entry = next((item for item in offered if item["operation"] == vote.choice), None)
        if entry is None:
            return vote
        goal = intent.ambiguous_goal(text, entry["kind"], entry["operation"])
        if goal:
            return Vote(CLARIFY, goal, (entry["operation"],))
        strange = left_over(text, entry)
        if not strange:
            return vote
        # Another operation that knows these words may be what was meant.
        others = [item["operation"] for item in offered if item is not entry and strange <= own_words(item)]
        return Vote(CLARIFY, "words_not_understood", (entry["operation"], *others))
