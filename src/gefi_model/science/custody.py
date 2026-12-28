"""The custodian's book of held-out case sets. The sets, their questions and their answers never come here.

The custodian keeps the cases somewhere that neither the author nor this repository can read. The book has one entry
for each thing that happened to a set, and every entry holds the digest of the one before, so that none can be changed
or left out later without a trace.

    registered -> released -> scored
         any of these -> exposed or retired, and then nothing more

A set is released once, for one plan and one generation. A second release would let somebody choose the better of two.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, Principal
from gefi_model.contracts.common import Digest, Identifier, ShortText, Timestamp, inconsistent

Event = Literal["registered", "released", "scored", "exposed", "retired"]
_NEXT: dict[Event | None, frozenset[Event]] = {
    None: frozenset({"registered"}),
    "registered": frozenset({"released", "exposed", "retired"}),
    "released": frozenset({"scored", "exposed", "retired"}),
    "scored": frozenset({"exposed", "retired"}),
    "exposed": frozenset(),
    "retired": frozenset(),
}


class CustodyEntry(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.custody-entry.v1"
    contract: Literal["gefi.model.custody-entry.v1"] = "gefi.model.custody-entry.v1"

    number: Annotated[int, Field(ge=0, le=1_000_000)]
    previous: Digest | None
    event: Event
    holdout: Digest = Field(description="Commitment to the set, made with a secret of the custodian.")
    custodian: Principal
    at: Timestamp
    cases: Annotated[int, Field(ge=1, le=1_000_000)] | None = None
    families: Annotated[int, Field(ge=1, le=1_000_000)] | None = None
    case_set: Digest | None = Field(default=None, description="Digest of the opaque case names, for the criteria.")
    model: Digest | None = None
    plan: Digest | None = None
    generation: Annotated[int, Field(ge=1, le=10_000)] | None = None
    released_to: Principal | None = None
    run: Digest | None = None
    reason: ShortText | None = Field(default=None, description="It must not say anything about a case.")
    by: Identifier | None = None

    @model_validator(mode="after")
    def _fields_of_the_event(self) -> Self:
        needed: dict[Event, set[str]] = {
            "registered": {"cases", "families", "case_set"},
            "released": {"model", "plan", "generation", "released_to"},
            "scored": {"run"},
            "exposed": {"reason", "by"},
            "retired": {"reason", "by"},
        }
        optional = set().union(*needed.values())
        given = {name for name in optional if getattr(self, name) is not None}
        if given != needed[self.event]:
            raise inconsistent(f"an entry for {self.event} has exactly its own fields")
        if self.custodian.kind != "human":
            raise inconsistent("a person keeps the cases")
        if self.released_to is not None and self.released_to.id.casefold() == self.custodian.id.casefold():
            raise inconsistent("the custodian does not evaluate")
        if (self.number == 0) != (self.previous is None):
            raise inconsistent("only the first entry has none before it")
        return self


def commitment(cases: bytes, secret: bytes) -> str:
    """A name for the set that says nothing about it. A bare digest of a short set could be guessed."""
    if len(secret) < 32:
        raise inconsistent("the custodian's secret needs at least 32 bytes")
    return hmac.new(secret, cases, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Uses:
    """What the book says about one set."""

    holdout: str
    state: Event
    custodian: Principal
    case_set: str
    model: str | None = None
    plan: str | None = None
    generation: int | None = None
    released_to: Principal | None = None
    run: str | None = None


def read_book(entries: Iterable[CustodyEntry]) -> tuple[dict[str, Uses], str | None, list[str]]:
    """The sets, the digest of the last entry, and what is wrong. A book with a problem proves nothing."""
    sets: dict[str, Uses] = {}
    head: str | None = None
    last_time = ""
    problems: set[str] = set()
    for number, entry in enumerate(entries):
        if entry.number != number or entry.previous != head:
            problems.add("book_chain_broken")
        if entry.at < last_time:
            problems.add("book_goes_back_in_time")
        head, last_time = entry.digest(), entry.at
        known = sets.get(entry.holdout)
        if entry.event not in _NEXT[known.state if known else None]:
            problems.add(f"book_{entry.event}_out_of_order")
            continue
        if known is None:
            sets[entry.holdout] = Uses(entry.holdout, entry.event, entry.custodian, str(entry.case_set))
            continue
        if known.custodian.id.casefold() != entry.custodian.id.casefold():
            problems.add("book_custodian_changed")
        sets[entry.holdout] = Uses(
            known.holdout,
            entry.event,
            known.custodian,
            known.case_set,
            entry.model or known.model,
            entry.plan or known.plan,
            entry.generation or known.generation,
            entry.released_to or known.released_to,
            entry.run or known.run,
        )
    return sets, head, sorted(problems)


def append(book: Sequence[CustodyEntry], **fields: object) -> tuple[CustodyEntry, ...]:
    """The book with one more entry. It is refused if the entry does not follow from the book."""
    before = book[-1].digest() if book else None
    longer = (*book, CustodyEntry.model_validate({"number": len(book), "previous": before, **fields}))
    _, _, problems = read_book(longer)
    if problems:
        raise inconsistent(", ".join(problems))
    return longer


__all__ = ["CustodyEntry", "Uses", "append", "commitment", "read_book"]
