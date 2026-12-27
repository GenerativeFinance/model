"""Documents for one round of a federated study: what the authority says, what the coordinator submits, what follows.

Only opaque references may name participants and institutions, and only synthetic metadata may be recorded. The two
input documents are kept apart because everything in the evidence is a statement by the party that wants a result.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, Integration, parse_timestamp
from gefi_model.contracts.common import (
    Code,
    CodedValueError,
    Count,
    Digest,
    Identifier,
    Model,
    Positive,
    ShortText,
    Timestamp,
)
from gefi_model.errors import ReasonCode

MAX_PARTICIPANTS = 10_000
MAX_AUTHORITY_SECONDS = 24 * 3600
ParticipantRef = Annotated[str, Field(pattern=r"^p_[0-9a-f]{32}$(?!\n)", description="From `reference`. Never a name.")]
InstitutionRef = Annotated[str, Field(pattern=r"^i_[0-9a-f]{32}$(?!\n)", description="From `reference`. Never a name.")]
Commitment = Annotated[
    str, Field(pattern=r"^[0-9a-f]{64}$(?!\n)", description="Keyed digest. Useless without the key.")
]
Decimal = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,5})(\.[0-9]{1,12})?$(?!\n)")]
Mode = Literal["simulation", "research", "production"]
Adjacency = Literal["add_or_remove_one", "replace_one"]
Scopes = Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=32)]
MIN_KEY = 32


def reference(key: bytes, study_id: str, kind: Literal["participant", "institution"], name: str) -> str:
    """An opaque reference that differs in every study. A plain digest of a name could be found by trying names."""
    if len(key) < MIN_KEY:
        raise ValueError("the key needs 32 bytes")
    parts = (b"gefi.model.study-reference.v1", kind.encode(), study_id.encode(), name.encode())
    found = hmac.new(key, b"".join(len(part).to_bytes(4) + part for part in parts), hashlib.sha256).hexdigest()
    return f"{kind[0]}_{found[:32]}"


def _once(values: Iterable[str], what: str) -> None:
    listed = list(values)
    if len(set(listed)) != len(listed):
        raise CodedValueError(ReasonCode.INCONSISTENT_CONTRACT, f"{what} occurs twice")


class StudyClaim(StrEnum):
    """What somebody says about a round. The compatibility matrix lists which of these anything can support."""

    SIMULATION_RAN = "simulation_ran"
    ELIGIBILITY_HELD = "eligibility_held_on_metadata"
    BOUND_RECORDED = "conditional_bound_recorded"
    AGGREGATE_RELEASE = "aggregate_release"
    SECURE_AGGREGATION = "secure_aggregation"
    DIFFERENTIAL_PRIVACY = "differential_privacy"
    PRIVATE_FEDERATION = "private_federation"
    PRODUCTION_READY = "production_ready"


class StudyApproval(Model):
    approval_id: Identifier
    expires_at: Timestamp


class Study(Model):
    study_id: Identifier
    purpose: Identifier
    data_scopes: Scopes
    data_class: Literal["public", "synthetic"]
    mode: Mode
    model_version_hash: Digest
    protocol_version: Identifier
    approval: StudyApproval | None = Field(description="Independent decision that this study may run.")


class PrivacyBudget(Model):
    """One protected scope. The recorded exposures include every earlier round, also of withdrawn participants."""

    protected_scope: Identifier
    adjacency: Adjacency
    delta: Decimal
    epsilon: Decimal
    exposures_before: Count


class StudyPolicy(Model):
    """Thresholds of the authority. With two contributors, or two institutions, each can subtract its own part."""

    policy_id: Identifier
    eligible_categories: Scopes
    minimum_participants: Annotated[int, Field(ge=3, le=MAX_PARTICIPANTS)]
    minimum_contributors: Annotated[int, Field(ge=3, le=MAX_PARTICIPANTS)]
    minimum_institutions: Annotated[int, Field(ge=3, le=MAX_PARTICIPANTS)]
    maximum_institution_percent: Annotated[int, Field(ge=1, le=100)]


class Participant(Model):
    participant: ParticipantRef
    institution: InstitutionRef
    category: Identifier


class ParticipantSet(Model):
    revision: Positive
    members: Annotated[tuple[Participant, ...], Field(min_length=1, max_length=MAX_PARTICIPANTS)]


class Consent(Model):
    """One participant's consent. It names the revision of the participant set that it was confirmed for."""

    consent_id: Identifier
    participant: ParticipantRef
    institution: InstitutionRef
    study_id: Identifier
    purpose: Identifier
    data_scopes: Scopes
    policy_id: Identifier
    set_revision: Positive
    not_before: Timestamp
    expires_at: Timestamp
    attestation: Digest | None = Field(description="Digest of the record that the institution keeps, or null.")


class ConsentWithdrawal(Model):
    """Final. It counts from the moment it is recorded, whatever its time says."""

    consent_id: Identifier
    at: Timestamp


class Round(Model):
    round_id: Identifier
    study_id: Identifier
    set_revision: Positive
    policy_id: Identifier
    model_version_hash: Digest
    opened_at: Timestamp
    closed_at: Timestamp | None


class StudyAuthority(Contract):
    """The authority's own record. Nothing in it may come from the evidence."""

    CONTRACT: ClassVar[str] = "gefi.model.federated-authority.v1"
    contract: Literal["gefi.model.federated-authority.v1"] = "gefi.model.federated-authority.v1"

    origin: Literal["synthetic"] = Field(description="No value admits a record about real participants.")
    as_of: Timestamp
    expires_at: Timestamp = Field(description="A withdrawal after `as_of` is not in here, so this ends within a day.")
    study: Study
    policy: StudyPolicy | None
    privacy_budget: PrivacyBudget | None
    participants: ParticipantSet
    consents: Annotated[tuple[Consent, ...], Field(max_length=MAX_PARTICIPANTS)]
    withdrawals: Annotated[tuple[ConsentWithdrawal, ...], Field(max_length=MAX_PARTICIPANTS)]
    rounds: Annotated[tuple[Round, ...], Field(max_length=1000)]

    @model_validator(mode="after")
    def _unambiguous(self) -> Self:
        _once((item.participant for item in self.participants.members), "a participant")
        _once((item.consent_id for item in self.consents), "a consent id")
        _once((item.participant for item in self.consents), "a participant's consent")
        _once((item.round_id for item in self.rounds), "a round")
        age = (parse_timestamp(self.expires_at) - parse_timestamp(self.as_of)).total_seconds()
        if not 0 < age <= MAX_AUTHORITY_SECONDS:
            raise CodedValueError(ReasonCode.INCONSISTENT_CONTRACT, "the record must end within a day")
        return self


class Contribution(Model):
    """That a participant's update went into the round. It has no field for the update itself."""

    participant: ParticipantRef
    institution: InstitutionRef
    round_id: Identifier
    set_revision: Positive
    model_version_hash: Digest
    protocol_version: Identifier


class AggregationEvidence(Model):
    backend: Identifier
    mode: Mode
    stated_minimum: Positive
    verification: Literal["unavailable", "not_run", "failed", "verified"]


class Exposure(Model):
    exposure_id: Identifier
    round_id: Identifier
    noise_multiplier: Decimal


class AccountingReceipt(Model):
    study_id: Identifier
    round_id: Identifier
    set_revision: Positive
    protected_scope: Identifier
    adjacency: Adjacency
    delta: Decimal
    epsilon: Decimal
    exposures: Annotated[tuple[Exposure, ...], Field(max_length=10_000)]


class StudyEvidence(Contract):
    """What the coordinator submits about one round. All of it is a claim."""

    CONTRACT: ClassVar[str] = "gefi.model.federated-evidence.v1"
    contract: Literal["gefi.model.federated-evidence.v1"] = "gefi.model.federated-evidence.v1"

    origin: Literal["synthetic"]
    study_id: Identifier
    round_id: Identifier
    set_revision: Positive
    policy_id: Identifier
    model_version_hash: Digest
    aggregation: AggregationEvidence
    contributions: Annotated[tuple[Contribution, ...], Field(max_length=MAX_PARTICIPANTS)]
    dropped: Annotated[tuple[ParticipantRef, ...], Field(max_length=MAX_PARTICIPANTS)]
    accounting: AccountingReceipt | None
    claims: Annotated[tuple[StudyClaim, ...], Field(max_length=len(StudyClaim))] = ()

    @model_validator(mode="after")
    def _unambiguous(self) -> Self:
        _once((item.participant for item in self.contributions), "a contribution")
        _once(self.dropped, "a dropped participant")
        if self.accounting is not None:
            _once((item.exposure_id for item in self.accounting.exposures), "an exposure")
        return self


class Unmet(Model):
    code: Code
    group: Code
    detail: ShortText


class StudyDecision(Contract):
    """Holds for exactly these inputs, until `valid_until`. It neither names nor counts participants or institutions."""

    CONTRACT: ClassVar[str] = "gefi.model.federated-decision.v1"
    contract: Literal["gefi.model.federated-decision.v1"] = "gefi.model.federated-decision.v1"

    study_id: Identifier
    round_id: Identifier
    authority_commitment: Commitment
    evidence_commitment: Commitment
    matrix_digest: Digest
    evaluated_at: Timestamp
    valid_until: Timestamp | None = Field(description="Null when it is already over.")
    strongest_claim: StudyClaim | None
    supported_claims: tuple[StudyClaim, ...]
    refused_claims: tuple[StudyClaim, ...] = Field(description="Claims in the evidence that go further.")
    unmet: Annotated[tuple[Unmet, ...], Field(min_length=1)]
    release: Literal["withheld"] = Field(
        default="withheld",
        description="Nothing at the product pin verifies an aggregate. Another value needs a new contract version.",
    )
    not_established: Annotated[tuple[ShortText, ...], Field(min_length=1)]
    integration: Literal[Integration.MOCK] = Integration.MOCK
    qualifies: Literal[False] = False


class InstitutionView(Contract):
    """What one institution may see: its own participants, and nothing that depends on anybody else's."""

    CONTRACT: ClassVar[str] = "gefi.model.federated-institution-view.v1"
    contract: Literal["gefi.model.federated-institution-view.v1"] = "gefi.model.federated-institution-view.v1"

    study_id: Identifier
    round_id: Identifier
    own_commitment: Commitment
    evaluated_at: Timestamp
    own_participants: Count
    own_contributions: Count
    unmet: tuple[Unmet, ...]
    release: Literal["withheld"] = "withheld"
    others: Literal["not_disclosed"] = "not_disclosed"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    qualifies: Literal[False] = False
