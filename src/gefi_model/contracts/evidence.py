"""EvidenceReference.v1: an immutable pointer to a source, with exact revision and content digest."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    Contract,
    DataClass,
    Digest,
    EvidenceClass,
    GitSha,
    Identifier,
    Model,
    Positive,
    RepoName,
    RepoPath,
    ShortText,
    Timestamp,
    inconsistent,
)


class GitLocator(Model):
    kind: Literal["git"] = "git"
    repo: RepoName
    commit_sha: GitSha
    path: RepoPath
    blob_sha: GitSha
    line_start: Positive | None = None
    line_end: Positive | None = None

    @model_validator(mode="after")
    def _lines(self) -> Self:
        if (self.line_start is None) != (self.line_end is None):
            raise inconsistent("line_start and line_end go together")
        if self.line_start is not None and self.line_end is not None and self.line_end < self.line_start:
            raise inconsistent("line_end precedes line_start")
        return self


class DriveLocator(Model):
    """Points at a document revision. The document text itself is never carried."""

    kind: Literal["drive"] = "drive"
    file_id: Identifier
    revision: Identifier
    section: ShortText | None = None


class GitHubLocator(Model):
    """Issue or pull request snapshot. `updated_at` pins the version that was read."""

    kind: Literal["github"] = "github"
    repo: RepoName
    item: Literal["issue", "pull_request"]
    number: Positive
    updated_at: Timestamp


class ReceiptLocator(Model):
    kind: Literal["receipt"] = "receipt"
    contract: Identifier
    digest: Digest


class FixtureLocator(Model):
    kind: Literal["fixture"] = "fixture"
    fixture_id: Identifier


Locator = Annotated[
    GitLocator | DriveLocator | GitHubLocator | ReceiptLocator | FixtureLocator,
    Field(discriminator="kind"),
]


class EvidenceReference(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.evidence-reference.v1"
    contract: Literal["gefi.model.evidence-reference.v1"] = "gefi.model.evidence-reference.v1"

    reference_id: Identifier
    title: ShortText
    locator: Locator
    content_sha256: Digest = Field(description="Digest of the exact cited bytes.")
    data_class: DataClass
    evidence_class: EvidenceClass
    retrieved_at: Timestamp

    @model_validator(mode="after")
    def _fixture_is_synthetic(self) -> Self:
        if self.locator.kind == "fixture" and (
            self.data_class is not DataClass.SYNTHETIC
            or self.evidence_class in (EvidenceClass.PRODUCTION_MEASURED, EvidenceClass.REPRODUCED)
        ):
            raise inconsistent("a fixture must be labelled synthetic and cannot claim real evidence")
        return self
