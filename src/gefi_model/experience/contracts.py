"""The lesson contract."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    Contract,
    Digest,
    GitSha,
    Identifier,
    Integration,
    Model,
    Positive,
    RepoName,
    RepoPath,
    ShortText,
    Timestamp,
    ToolchainEntry,
    inconsistent,
    require_unique,
)

Text = Annotated[str, Field(min_length=1, max_length=4_000)]


class IssueRef(Model):
    repo: RepoName
    number: Positive


class RootCause(Model):
    category: Literal[
        "module_resolution", "fixture_mismatch", "configuration", "dependency", "timing", "data_contract"
    ] = Field(description="Categories of the product's repair receipt.")
    explanation: Text


class FailedApproach(Model):
    approach: ShortText
    evidence_digest: Digest = Field(description="Digest of the receipt that shows it failing.")


class AffectedSymbol(Model):
    """The code a lesson is about, identified by content, so that unrelated edits do not matter."""

    path: RepoPath
    symbol: ShortText
    defective_sha256: Digest = Field(description="Digest of the symbol's source at the failing revision.")
    repaired_sha256: Digest = Field(description="Digest of the symbol's source at the fixing revision.")


class LessonSource(Model):
    source_id: Identifier
    revision: Identifier


class Lesson(Contract):
    """What one repair teaches. Immutable, and only a candidate until it is reproduced, probed and reviewed."""

    CONTRACT: ClassVar[str] = "gefi.model.lesson.v1"
    contract: Literal["gefi.model.lesson.v1"] = "gefi.model.lesson.v1"

    lesson_id: Identifier
    project: Identifier
    author: Identifier
    origin: Literal["human", "ai_generated", "imported"]
    issue: IssueRef
    family: Identifier = Field(description="Incident family. Variants of one incident share it, also across splits.")
    symptom: Text
    conditions: Text = Field(description="What is needed to reproduce the failure.")
    cause: RootCause
    failed_approaches: Annotated[tuple[FailedApproach, ...], Field(max_length=16)] = ()
    counterexample: Text = Field(description="A similar symptom for which this lesson is wrong.")
    repair: Text
    failing_revision: GitSha
    fixing_revision: GitSha
    receipt_digest: Digest = Field(description="The product's repair receipt.")
    regression_test: RepoPath
    affected: Annotated[tuple[AffectedSymbol, ...], Field(min_length=1, max_length=32)]
    dependencies: Annotated[tuple[ToolchainEntry, ...], Field(max_length=64)] = Field(
        description="Exact versions the lesson depends on."
    )
    sources: Annotated[tuple[LessonSource, ...], Field(min_length=1, max_length=16)]
    exposed_to_fix: bool = Field(description="True if whoever repaired it could have seen the reference fix.")
    integration: Integration
    known_at: Timestamp
    valid_from: Timestamp
    expires_at: Timestamp
    revoke_when: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=16)] = Field(
        description="Conditions a person must watch, besides those that are checked on every read."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.valid_from >= self.expires_at:
            raise inconsistent("a lesson must be valid for some time")
        if self.failing_revision == self.fixing_revision:
            raise inconsistent("the failing and fixing revisions must differ")
        if all(item.defective_sha256 == item.repaired_sha256 for item in self.affected):
            raise inconsistent("the repair must change an affected symbol")
        require_unique([f"{item.path}\0{item.symbol}" for item in self.affected], "affected symbol")
        require_unique([item.name for item in self.dependencies], "dependency")
        require_unique([f"{item.source_id}@{item.revision}" for item in self.sources], "source")
        return self
