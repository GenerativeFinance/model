"""`gefi.model.investigation.v1`: ranked explanations of one failing test, and what replays showed about them."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Integration
from gefi_model.contracts.common import (
    Contract,
    Count,
    Digest,
    FailureReason,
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

Paths = Annotated[tuple[RepoPath, ...], Field(min_length=1, max_length=2000)]
Tested = Literal["untested", "confirmed", "refuted", "inconclusive"]


class Symptom(Model):
    test_id: ShortText
    test_path: RepoPath
    check: ShortText | None = None
    fingerprint: ShortText | None = None
    message: ShortText | None = Field(default=None, description="Untrusted text from the failing tool.")
    seen_at: Timestamp = Field(description="Nothing learned after this moment is used.")


class Hypothesis(Model):
    rank: Positive
    paths: Paths = Field(description="Files that have to be reverted together, such as both sides of a rename.")
    symbols: Annotated[tuple[ShortText, ...], Field(max_length=64)] = ()
    kind: Literal["source", "test", "data", "dependency", "configuration", "document"]
    score: int
    supports: Annotated[tuple[ShortText, ...], Field(max_length=16)] = ()
    against: Annotated[tuple[ShortText, ...], Field(max_length=16)] = ()
    lessons: Annotated[tuple[Identifier, ...], Field(max_length=16)] = ()
    commits: Annotated[tuple[GitSha, ...], Field(max_length=16)] = Field(
        default=(), description="Commits in the range that touched these files, newest first."
    )
    result: Tested = "untested"


class ReplayRecord(Model):
    purpose: Literal["control_failing", "control_good", "counterfactual", "repeat_failing", "repeat_counterfactual",
                     "combination"]  # fmt: skip
    reverted: Count = Field(description="How many changed files were put back to the good commit.")
    patch_digest: Digest
    outcome: Literal["passed", "failed", "not_run", "unavailable"]
    receipt_digest: Digest | None
    wall_ms: Count | None


class Investigation(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.investigation.v1"
    contract: Literal["gefi.model.investigation.v1"] = "gefi.model.investigation.v1"

    repo: RepoName
    symptom: Symptom
    good_sha: GitSha | None
    bad_sha: GitSha
    changed_files: Count
    status: Literal["confirmed", "hypotheses", "abstained"]
    failure: FailureReason | None = None
    cause: Paths | None = Field(default=None, description="Set only after a counterfactual, two controls and repeats.")
    hypotheses: Annotated[tuple[Hypothesis, ...], Field(max_length=50)] = ()
    omitted_hypotheses: Count = 0
    confounders: Annotated[tuple[ShortText, ...], Field(max_length=32)] = ()
    replays: Annotated[tuple[ReplayRecord, ...], Field(max_length=64)] = ()
    next_replay: Paths | None = Field(default=None, description="Revert these files and run the test once more.")
    withheld_lessons: Annotated[tuple[ShortText, ...], Field(max_length=32)] = ()
    integration: Integration

    @model_validator(mode="after")
    def _causal(self) -> Self:
        if (self.status == "confirmed") != (self.cause is not None):
            raise inconsistent("a cause is named exactly when it is confirmed")
        if (self.status == "abstained") != (self.failure is not None):
            raise inconsistent("an abstention needs a reason, and only an abstention has one")
        if self.status == "confirmed":
            seen = {(r.purpose, r.outcome) for r in self.replays}
            fixed = ("counterfactual", "passed") in seen or ("combination", "passed") in seen
            needed = {("control_failing", "failed"), ("control_good", "passed"), ("repeat_failing", "failed"),
                      ("repeat_counterfactual", "passed")}  # fmt: skip
            if not fixed or not needed <= seen:
                raise inconsistent("a confirmed cause needs a causal replay, its controls and their repeats")
        return self
