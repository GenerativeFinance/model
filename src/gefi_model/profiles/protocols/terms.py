"""Documents beside those in `study.py`: what each institution allows, the order of rounds, what a backend says.

Version 1 of the authority's record and of the evidence is frozen, so these are contracts of their own. Each is bound to
the exact document that it goes with. `StudyTerms` comes from the authority and `RoundRecord` from the coordinator.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import (
    Digest,
    GitSha,
    Identifier,
    Model,
    Positive,
    ShortText,
    Timestamp,
)
from gefi_model.profiles.protocols.study import (
    MAX_PARTICIPANTS,
    Commitment,
    Decimal,
    InstitutionRef,
    Scopes,
    StudyClaim,
    Unmet,
    once,
)

Days = Annotated[int, Field(ge=1, le=3650)]


class BackendVersion(Model):
    backend: Identifier
    version: GitSha = Field(description="Product revision that the backend was built from.")


class InstitutionPolicy(Model):
    """What one institution allows for its own participants. It can only narrow what the study may do."""

    policy_id: Identifier
    institution: InstitutionRef
    purposes: Scopes
    data_scopes: Scopes
    backends: Annotated[tuple[BackendVersion, ...], Field(min_length=1, max_length=32)]
    minimum_contributors: Annotated[int, Field(ge=3, le=MAX_PARTICIPANTS)]
    minimum_institutions: Annotated[int, Field(ge=3, le=MAX_PARTICIPANTS)]
    epsilon: Decimal
    delta: Decimal
    maximum_retention_days: Days
    not_before: Timestamp
    expires_at: Timestamp
    attestation: Digest | None = Field(description="Digest of the record that the institution keeps, or null.")


class ConsentVersion(Model):
    """Which text a participant agreed to, and how often the consent was given again since."""

    consent_id: Identifier
    text_version: Identifier
    record_version: Positive


class RoundPlan(Model):
    round_id: Identifier
    number: Positive
    previous_round: Identifier | None = Field(description="The last round before it that was not abandoned.")
    set_commitment: Commitment = Field(description="From `set_commitment`. It changes with every member.")
    abandoned: bool = Field(description="Ended without a result. No result may be decided for it later.")


class StudyTerms(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.federated-terms.v1"
    contract: Literal["gefi.model.federated-terms.v1"] = "gefi.model.federated-terms.v1"

    origin: Literal["synthetic"]
    study_id: Identifier
    authority_commitment: Commitment = Field(description="Of the one authority record that these terms belong to.")
    consent_text_version: Identifier
    retention_days: Days
    backends: Annotated[tuple[BackendVersion, ...], Field(max_length=32)]
    institutions: Annotated[tuple[InstitutionPolicy, ...], Field(max_length=MAX_PARTICIPANTS)]
    consents: Annotated[tuple[ConsentVersion, ...], Field(max_length=MAX_PARTICIPANTS)]
    rounds: Annotated[tuple[RoundPlan, ...], Field(max_length=1000)]

    @model_validator(mode="after")
    def _unambiguous(self) -> Self:
        once((item.institution for item in self.institutions), "an institution's policy")
        once((item.consent_id for item in self.consents), "a consent version")
        once((item.round_id for item in self.rounds), "a planned round")
        once((str(item.number) for item in self.rounds), "a round number")
        return self


class AggregationStatement(Model):
    """What the backend says about its run. It is no proof, whatever it says."""

    backend: Identifier
    version: GitSha
    round_id: Identifier
    set_commitment: Commitment
    contributors: Positive
    exchange: Digest | None = Field(description="Digest of the recorded protocol exchange, or null.")


class RoundRecord(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.federated-round-record.v1"
    contract: Literal["gefi.model.federated-round-record.v1"] = "gefi.model.federated-round-record.v1"

    origin: Literal["synthetic"]
    study_id: Identifier
    round_id: Identifier
    number: Positive
    evidence_digest: Digest
    previous_evidence: Commitment | None = Field(description="`evidence_commitment` of the decision before this one.")
    aggregation: AggregationStatement


class Reproduction(Model):
    """With the same documents, key and history, the same rules give the same decision to the byte."""

    rules_digest: Digest
    terms_commitment: Commitment
    record_commitment: Commitment
    exchange_commitment: Commitment | None = Field(description="Keyed, because an exchange tells the cohort size.")
    history_head: Digest | None = Field(description="Last entry of the book that was used. Null without one.")


class AssuranceDecision(Contract):
    """Like the decision about one round, and never better than it. It names and counts nobody."""

    CONTRACT: ClassVar[str] = "gefi.model.federated-assurance-decision.v1"
    contract: Literal["gefi.model.federated-assurance-decision.v1"] = "gefi.model.federated-assurance-decision.v1"

    study_id: Identifier
    round_id: Identifier
    base_decision: Digest = Field(description="Digest of the gefi.model.federated-decision.v1 for the same round.")
    evidence_commitment: Commitment
    evaluated_at: Timestamp
    valid_until: Timestamp | None
    strongest_claim: StudyClaim | None
    supported_claims: tuple[StudyClaim, ...]
    refused_claims: tuple[StudyClaim, ...]
    unmet: Annotated[tuple[Unmet, ...], Field(min_length=1)]
    reproduction: Reproduction
    release: Literal["withheld"] = "withheld"
    not_established: Annotated[tuple[ShortText, ...], Field(min_length=1)]
    integration: Literal[Integration.MOCK] = Integration.MOCK
    qualifies: Literal[False] = False
