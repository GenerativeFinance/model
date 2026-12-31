"""How good a specialist has to be, as its owner decided it. No number here has a default.

A stage that the owner left out stays open and blocks. The programme's issue asks for all cases in S2, so nothing less
is accepted there. Its 90% for S3 is a proposal, which an owner may take over or replace.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, Principal
from gefi_model.contracts.common import Digest, Identifier, Model, Timestamp, inconsistent, require_order

SCIENTIFIC_SUITE = "gefi.specialist.s0-s5.v1"

Stage = Literal[
    "s0_profile",
    "s1_retrieval",
    "s2_deterministic_tools",
    "s3_blinded_competence",
    "s4_composition",
    "s5_change_control",
]
STAGES: tuple[Stage, ...] = (
    "s0_profile",
    "s1_retrieval",
    "s2_deterministic_tools",
    "s3_blinded_competence",
    "s4_composition",
    "s5_change_control",
)


class StageCriterion(Model):
    stage: Stage
    metric: Literal["representative_success"] = Field(
        description="Right answers among the representative cases. A case without an answer stays in the denominator."
    )
    good: Annotated[int, Field(ge=1, le=1_000_000)]
    of: Annotated[int, Field(ge=1, le=1_000_000)]
    min_cases: Annotated[int, Field(ge=1, le=1_000_000)]
    min_families: Annotated[int, Field(ge=1, le=1_000_000)]
    case_set: Digest = Field(description="Digest of the frozen cases. Other cases are another question.")
    controls: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=32)] = Field(
        description="Controls that have to run beside the cases, such as a baseline or shuffled labels."
    )

    @model_validator(mode="after")
    def _possible(self) -> Self:
        if self.good > self.of:
            raise inconsistent("a criterion cannot ask for more than all cases")
        if self.stage == "s2_deterministic_tools" and self.good != self.of:
            raise inconsistent("the deterministic checks have to hold in all cases")
        if self.min_families > self.min_cases:
            raise inconsistent("there cannot be more families than cases")
        if len(set(self.controls)) != len(self.controls):
            raise inconsistent("a control is named once")
        return self


class ScientificCriteria(Contract):
    """One decision of one person about one model and one claim. Another version needs another decision."""

    CONTRACT: ClassVar[str] = "gefi.model.scientific-criteria.v1"
    contract: Literal["gefi.model.scientific-criteria.v1"] = "gefi.model.scientific-criteria.v1"

    criteria_id: Identifier
    model: Digest
    claim: Identifier = Field(description="The one task that the runs are about. Studies of other tasks do not count.")
    stages: Annotated[tuple[StageCriterion, ...], Field(min_length=1, max_length=6)]
    custodian: Principal
    decided_by: Principal
    decision: Identifier = Field(description="Where the decision is recorded.")
    decided_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _decision(self) -> Self:
        if len({s.stage for s in self.stages}) != len(self.stages):
            raise inconsistent("a stage has one criterion")
        if self.decided_by.kind != "human":
            raise inconsistent("a person decides about criteria")
        if self.custodian.id.casefold() == self.decided_by.id.casefold():
            raise inconsistent("the custodian of the cases does not set the criteria")
        require_order(self.decided_at, self.expires_at, "criteria")
        return self

    @property
    def open_stages(self) -> tuple[Stage, ...]:
        given = {s.stage for s in self.stages}
        return tuple(s for s in STAGES if s not in given)


def criteria_problems(
    criteria: ScientificCriteria | None, model: str, claim: str, owner: Principal, evaluator: Principal, now: str
) -> list[str]:
    """Why these criteria do not hold for this question. An open stage is reported by its own evaluation."""
    if criteria is None:
        return ["criteria_not_approved_by_owner"]
    decided = criteria.decided_by.id.casefold()
    checks = {
        "criteria_for_another_model": criteria.model != model,
        "criteria_for_another_claim": criteria.claim != claim,
        "criteria_outside_validity": not criteria.decided_at <= now < criteria.expires_at,
        "criteria_set_by_a_participant": decided in {owner.id.casefold(), evaluator.id.casefold()},
    }
    return [name for name, bad in checks.items() if bad]


__all__ = ["STAGES", "ScientificCriteria", "Stage", "StageCriterion", "criteria_problems"]
