"""What an independent reviewer gets: what the receipt rests on, and what nobody checked. It decides nothing."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, Integration, Principal
from gefi_model.contracts.common import Code, Count, Digest, Identifier, Model, ShortText, Timestamp, inconsistent
from gefi_model.science.criteria import STAGES, Stage


class StageEvidence(Model):
    stage: Stage
    state: Literal["scored", "not_run", "several_runs"]
    runs: tuple[Digest, ...]
    good: Count | None = None
    cases: Count | None = None
    families: Count | None = None
    interval_percent: tuple[Identifier, Identifier] | None = Field(
        default=None, description="95%, over families. As text, because a fraction has no canonical form."
    )
    required: Identifier | None = Field(default=None, description="As good/of. Null if no owner decided.")
    abstained: Count | None = None
    unavailable: Count | None = None
    failures: Annotated[tuple[Identifier, ...], Field(max_length=200)] = Field(
        default=(), description="Opaque names of failed cases."
    )
    replay: Literal["reproduced", "not_reproduced", "not_run"]
    blockers: tuple[Code, ...]


class ReviewPackage(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.scientific-review-package.v1"
    contract: Literal["gefi.model.scientific-review-package.v1"] = "gefi.model.scientific-review-package.v1"

    receipt: Digest = Field(description="The review receipt has to name exactly this digest.")
    outcome: Literal["qualified", "not_qualified", "inconclusive"]
    model: Digest
    claim: Identifier
    criteria: Digest | None
    custody_head: Digest | None
    generation: Annotated[int, Field(ge=1, le=10_000)]
    stages: Annotated[tuple[StageEvidence, ...], Field(min_length=6, max_length=6)]
    blockers: tuple[Code, ...]
    rights: dict[Digest, tuple[Code, ...]] = Field(description="Open points about the use of each dataset.")
    withdrawn_checked_at: Timestamp
    integration: Integration
    may_not_review: Annotated[tuple[Principal, ...], Field(min_length=1, max_length=64)]
    to_check: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=32)]
    not_checked: tuple[ShortText, ...]
    decision: Literal["open"] = "open"

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if tuple(s.stage for s in self.stages) != STAGES:
            raise inconsistent("a package shows all six stages in order")
        if self.outcome == "qualified" and (self.blockers or self.integration is not Integration.INTEGRATED):
            raise inconsistent("a qualified receipt has no open point and rests on no mock")
        return self


def may_not_review(people: Iterable[Principal]) -> tuple[Principal, ...]:
    """Everybody who had a part, once each."""
    found = {(p.kind, p.id.casefold()): p for p in people}
    return tuple(found[key] for key in sorted(found))


__all__ = ["ReviewPackage", "StageEvidence", "may_not_review"]
