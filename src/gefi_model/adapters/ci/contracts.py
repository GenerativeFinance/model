"""`gefi.model.ci-receipt.v1` (what GitHub said about one job attempt) and `gefi.model.ci-explanation.v1`."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import EvidenceReference, Integration
from gefi_model.contracts.common import (
    Code,
    Contract,
    Count,
    Digest,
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

Outcome = Literal[
    "code_failure", "infrastructure_failure", "flaky", "skipped", "cancelled", "missing_evidence", "expired_evidence",
    "rejected_evidence", "unsupported", "passed",
]  # fmt: skip
Confidence = Literal["supported", "likely", "possible"]
Lane = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,63}$(?!\n)")]


class ArtifactIdentity(Model):
    id: Positive
    name: Identifier
    sha256: Digest = Field(description="GitHub's own digest of the archive. The bytes must match it.")
    expires_at: Timestamp


class CiReceipt(Contract):
    """Facts from the GitHub API, held apart from the artifact so that the artifact cannot vouch for itself."""

    CONTRACT: ClassVar[str] = "gefi.model.ci-receipt.v1"
    contract: Literal["gefi.model.ci-receipt.v1"] = "gefi.model.ci-receipt.v1"

    repo: RepoName
    workflow_path: RepoPath
    workflow_sha: GitSha = Field(description="Commit whose copy of the workflow ran.")
    event: Annotated[str, Field(pattern=r"^[a-z_]{2,40}$(?!\n)")]
    head_sha: GitSha
    tested_sha: GitSha = Field(description="Commit that was checked out. For a pull request it is the merge commit.")
    run_id: Positive
    run_attempt: Annotated[int, Field(ge=1, le=9999)]
    lane: Lane = Field(description="Job key in the workflow, which is also the lane name.")
    job_id: Positive | None = None
    conclusion: Literal[
        "success", "failure", "cancelled", "skipped", "timed_out", "startup_failure", "neutral", "action_required"
    ]
    failed_phase: Literal["setup", "lane", "after"] | None = Field(
        default=None, description="Where the first failed step sits relative to the step that runs the lane."
    )
    artifact_state: Literal["available", "expired", "absent"]
    artifact: ArtifactIdentity | None = None
    observed_at: Timestamp
    integration: Integration = Field(description="mock for a synthetic fixture.")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.event == "pull_request" and self.tested_sha == self.head_sha:
            raise inconsistent("a pull_request run tests a merge commit, not the head of the branch")
        if self.event == "push" and self.tested_sha != self.head_sha:
            raise inconsistent("a push run tests its own head")
        if (self.artifact_state == "absent") != (self.artifact is None):
            raise inconsistent("an artifact identity is required exactly when the artifact exists or existed")
        if self.failed_phase is not None and self.conclusion in ("success", "skipped", "startup_failure"):
            raise inconsistent("this conclusion has no failed step")
        return self


class RunBinding(Model):
    """The one run attempt that every statement in an explanation is about."""

    repo: RepoName
    workflow_path: RepoPath
    workflow_sha: GitSha
    event: str
    head_sha: GitSha
    tested_sha: GitSha
    run_id: Positive
    run_attempt: Positive
    lane: Lane
    job_id: Positive | None
    conclusion: str
    artifact_id: Positive | None
    artifact_sha256: Digest | None
    manifest_sha256: Digest | None
    receipt_digest: Digest


class Diagnosis(Model):
    outcome: Outcome
    confidence: Confidence
    check: ShortText | None = Field(default=None, description="Null for a statement about the whole job.")
    reason: Code
    basis: ShortText


class FailureSite(Model):
    """The first failure that verified evidence supports. Text comes from the artifact and is untrusted data."""

    check: ShortText
    kind: ShortText | None
    fingerprint: ShortText | None
    test_id: ShortText | None
    file: ShortText | None
    line: Positive | None
    message: ShortText | None
    message_warning: Code | None = None
    symbol: ShortText | None = None
    source: EvidenceReference | None = Field(default=None, description="The failing code at the tested commit.")


class AffectedPath(Model):
    path: RepoPath
    symbol: ShortText | None
    relation: Literal["failing_file", "called_by_failing_test", "imported_by_failing_test"]


class ReplayCommand(Model):
    """A proposal for an isolated executor. It is built from fixed templates and never run by this package."""

    scope: Literal["test", "file", "check", "lane"]
    cwd: RepoPath
    argv: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=32)]
    environment: dict[str, ShortText]


class AssertionSummary(Model):
    group: ShortText
    binding: Literal["bound", "evidence_missing", "rejected"]
    passed: Count = 0
    failed: Count = 0
    skipped: Count = 0
    unknown: Count = Field(default=0, description="Expected assertions with no outcome. Never counted as passed.")


class CiExplanation(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.ci-explanation.v1"
    contract: Literal["gefi.model.ci-explanation.v1"] = "gefi.model.ci-explanation.v1"

    authority: Literal["informational"] = Field(
        default="informational", description="This document cannot set or satisfy Platform / Required."
    )
    run: RunBinding
    integration: Integration
    evidence: Literal["verified", "evidence_missing", "expired", "rejected", "absent"]
    evidence_findings: Annotated[tuple[ShortText, ...], Field(max_length=64)] = ()
    outcome: Outcome
    confidence: Confidence
    diagnoses: Annotated[tuple[Diagnosis, ...], Field(min_length=1, max_length=256)]
    conflicts: Annotated[tuple[ShortText, ...], Field(max_length=16)] = ()
    first_failure: FailureSite | None = None
    affected: Annotated[tuple[AffectedPath, ...], Field(max_length=64)] = ()
    next_command: ReplayCommand | None = None
    assertions: Annotated[tuple[AssertionSummary, ...], Field(max_length=64)] = ()
    unknowns: Annotated[tuple[ShortText, ...], Field(max_length=64)] = ()
    fingerprint_policy: ShortText | None = None

    @model_validator(mode="after")
    def _attributed(self) -> Self:
        if self.evidence != "verified" and (self.first_failure or self.assertions or self.affected):
            raise inconsistent("only verified evidence can name a failure")
        if self.outcome == "passed" and self.evidence != "verified":
            raise inconsistent("only verified evidence can show a pass")
        return self
