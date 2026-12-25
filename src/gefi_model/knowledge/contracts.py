"""Wire contracts of the knowledge systems. Published through `gefi_model.plugins.knowledge`."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    Code,
    Contract,
    Count,
    Digest,
    GitSha,
    Identifier,
    Model,
    RepoName,
    RepoPath,
    ShortText,
    Timestamp,
    inconsistent,
    require_unique,
)


class Right(StrEnum):
    """The product's six rights (`store/rights.py`). No right implies another."""

    STORAGE = "storage"
    INDEX = "index"
    RAG = "rag"
    COMMERCIAL = "commercial"
    TRAINING = "training"
    REDISTRIBUTION = "redistribution"


class SourceRevision(Contract):
    """One exact revision of one source. A link or a successful read never implies a right."""

    CONTRACT: ClassVar[str] = "gefi.model.source-revision.v1"
    contract: Literal["gefi.model.source-revision.v1"] = "gefi.model.source-revision.v1"

    source_id: Identifier
    system: Literal["drive", "git", "web", "register", "fixture"]
    alias: ShortText
    revision: Identifier
    content_sha256: Digest | None = Field(description="Null until storage is granted and the bytes are read.")
    observed_at: Timestamp
    fresh_until: Timestamp
    registered_by: Identifier

    @model_validator(mode="after")
    def _fresh(self) -> Self:
        if self.fresh_until <= self.observed_at:
            raise inconsistent("a revision must be fresh for some time")
        return self


class RightsDecision(Contract):
    """One decision on one right for one source revision."""

    CONTRACT: ClassVar[str] = "gefi.model.rights-decision.v1"
    contract: Literal["gefi.model.rights-decision.v1"] = "gefi.model.rights-decision.v1"

    source_id: Identifier
    revision: Identifier
    right: Right
    decision: Literal["granted", "denied", "unknown"]
    basis: Literal["owner_statement", "licence_review", "contract"] = Field(
        description="Being able to open a source is not a basis."
    )
    basis_digest: Digest
    decided_by: Identifier
    decided_at: Timestamp
    expires_at: Timestamp


class SourceLocator(Model):
    kind: Literal["heading", "paragraph", "page", "range", "lines", "symbol", "record"]
    value: ShortText


class ClaimEvidence(Model):
    source_id: Identifier
    revision: Identifier
    locator: SourceLocator
    quote_sha256: Digest = Field(description="Digest of the exact cited bytes. The text stays in the private store.")
    stance: Literal["supports", "refutes"]


class DecisionProof(Model):
    type: Literal["decision"] = "decision"
    authority: Identifier
    record_digest: Digest
    decided_at: Timestamp


class GitProof(Model):
    type: Literal["git"] = "git"
    repo: RepoName
    commit_sha: GitSha
    path: RepoPath
    blob_sha: GitSha


class ReproductionProof(Model):
    type: Literal["reproduction"] = "reproduction"
    executor: Identifier
    receipt_digest: Digest


class ClaimKind(StrEnum):
    RESEARCH_PROPOSAL = "research_proposal"
    ACCEPTED_DECISION = "accepted_decision"
    IMPLEMENTATION_FACT = "implementation_fact"
    REPRODUCED_RESULT = "reproduced_result"


_PROOF: dict[ClaimKind, type[Model] | None] = {
    ClaimKind.RESEARCH_PROPOSAL: None,
    ClaimKind.ACCEPTED_DECISION: DecisionProof,
    ClaimKind.IMPLEMENTATION_FACT: GitProof,
    ClaimKind.REPRODUCED_RESULT: ReproductionProof,
}


class Confidence(Model):
    level: Literal["low", "medium", "high"]
    rationale: ShortText


class Claim(Contract):
    """One statement with exact evidence. Immutable: a correction is a new claim that supersedes this one."""

    CONTRACT: ClassVar[str] = "gefi.model.claim.v1"
    contract: Literal["gefi.model.claim.v1"] = "gefi.model.claim.v1"

    claim_id: Identifier
    statement: Annotated[str, Field(min_length=1, max_length=4_000)]
    kind: ClaimKind
    origin: Literal["human", "ai_generated", "imported"]
    author: Identifier
    project: Identifier
    topic: Identifier
    known_at: Timestamp
    valid_from: Timestamp
    expires_at: Timestamp
    confidence: Confidence
    evidence: Annotated[tuple[ClaimEvidence, ...], Field(min_length=1, max_length=32)]
    derived_from: Annotated[tuple[Identifier, ...], Field(max_length=32)] = ()
    supersedes: Annotated[tuple[Identifier, ...], Field(max_length=8)] = ()
    proof: Annotated[DecisionProof | GitProof | ReproductionProof, Field(discriminator="type")] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        wanted = _PROOF[self.kind]
        if (wanted is None) != (self.proof is None) or (wanted and not isinstance(self.proof, wanted)):
            raise inconsistent("each kind of claim needs its own kind of proof")
        if self.valid_from >= self.expires_at:
            raise inconsistent("a claim must be valid for some time")
        if not any(item.stance == "supports" for item in self.evidence):
            raise inconsistent("a claim needs supporting evidence")
        related = [*self.derived_from, *self.supersedes]
        require_unique(related, "related claim")
        if self.claim_id in related:
            raise inconsistent("a claim cannot refer to itself")
        return self

    @property
    def needs_verification(self) -> bool:
        """Only a proposal that a person wrote or imported can be admitted, as a proposal, without a separate check."""
        return self.origin == "ai_generated" or self.kind is not ClaimKind.RESEARCH_PROPOSAL


class AdmissionDecision(Contract):
    """A reviewer's decision, bound to the exact claim, policy, rights and verification it was made on."""

    CONTRACT: ClassVar[str] = "gefi.model.admission-decision.v1"
    contract: Literal["gefi.model.admission-decision.v1"] = "gefi.model.admission-decision.v1"

    subject_id: Identifier
    subject_digest: Digest
    policy_digest: Digest
    rights_digest: Digest
    verification_digest: Digest | None
    reviewer: Identifier
    decision: Literal["admit", "reject"]
    reason: ShortText
    decided_at: Timestamp


RightState = Literal["granted", "denied", "unknown", "absent", "expired"]


class ManifestItem(Model):
    item: ShortText = Field(description="Position in the import. The public form never names a file.")
    title: ShortText | None
    file_id: Identifier | None
    media_type: ShortText
    revision: Identifier | None
    content_sha256: Digest | None
    status: Literal["published", "refused", "withdrawn"]
    reason: Code | None
    rights: dict[Right, RightState]
    chunks: Count
    quarantined_chunks: Count


class ManifestConflict(Model):
    kind: Literal["same_title", "same_content"]
    items: Annotated[tuple[ShortText, ...], Field(min_length=2, max_length=10_000)]


class ImportManifest(Contract):
    """Outcome of one Drive import. The public form has no titles, file IDs, revisions or digests of private text."""

    CONTRACT: ClassVar[str] = "gefi.model.import-manifest.v1"
    contract: Literal["gefi.model.import-manifest.v1"] = "gefi.model.import-manifest.v1"

    source_alias: Identifier
    generation: Count
    visibility: Literal["private", "public"]
    observed_at: Timestamp
    items: Annotated[tuple[ManifestItem, ...], Field(max_length=10_000)]
    conflicts: Annotated[tuple[ManifestConflict, ...], Field(max_length=10_000)]

    @model_validator(mode="after")
    def _public_is_minimal(self) -> Self:
        if self.visibility == "public" and any(
            (i.title, i.file_id, i.revision, i.content_sha256) != (None, None, None, None) for i in self.items
        ):
            raise inconsistent("a public manifest cannot identify private sources")
        return self


CONTRACTS: tuple[type[Contract], ...] = (SourceRevision, RightsDecision, Claim, AdmissionDecision, ImportManifest)
