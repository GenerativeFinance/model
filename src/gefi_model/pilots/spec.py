"""What a pilot is: an exact pair of commits, the files to load, the tests, and one file a writer may change."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, ValidationError, model_validator

from gefi_model.canonical import canonical_bytes, sha256_hex, strict_loads
from gefi_model.contracts.common import Digest, GitSha, Identifier, Model, Positive, RepoName, RepoPath, ShortText
from gefi_model.errors import ContractError, ReasonCode


class SuiteFile(Model):
    """One Node test file. Tests are named by position, because the file's digest is fixed."""

    name: Identifier
    path: RepoPath
    sha256: Digest
    tests: Positive
    names_sha256: Digest
    """Digest of the test names in order. Node reports a file that exits early as one passed test with another name."""
    fails_before: tuple[Positive, ...] = ()
    """Positions that fail on the broken commit. All others must pass there."""

    @model_validator(mode="after")
    def _in_range(self) -> Self:
        if any(n > self.tests for n in self.fails_before):
            raise ValueError("a failing position is beyond the last test")
        return self

    def test_id(self, position: int) -> str:
        return f"{self.name}#{position}"

    @property
    def test_ids(self) -> tuple[str, ...]:
        return tuple(self.test_id(n) for n in range(1, self.tests + 1))


class PilotSpec(Model):
    pilot_id: Identifier
    title: ShortText
    repo: RepoName
    failing_sha: GitSha
    fixing_sha: GitSha
    load: Annotated[tuple[RepoPath, ...], Field(min_length=1)]
    """Files and directories copied out of the commit. Nothing else is available to the tests."""
    writable: RepoPath
    workdir: RepoPath
    node_arguments: tuple[ShortText, ...] = ()
    existing: SuiteFile
    """Already in the broken commit. It guards unrelated behaviour."""
    regression: SuiteFile
    """Written for the pilot and added beside the code when tests run."""
    upstream: SuiteFile
    """The product's own test from the fixing commit. The writer's run never uses it."""


class Pilot:
    """A specification and the files next to it, each checked against its digest."""

    def __init__(self, directory: Path) -> None:
        try:
            raw = (directory / "pilot.json").read_bytes()
            self.spec = PilotSpec.model_validate_json(canonical_bytes(strict_loads(raw)))
            self.issue = (directory / "issue.md").read_text(encoding="utf-8")
            self.regression = (directory / "regression.test.mjs").read_bytes()
            self.candidate = (directory / "candidate.ts").read_bytes()
        except OSError as error:
            raise ContractError(ReasonCode.NOT_FOUND, f"incomplete pilot: {type(error).__name__}") from None
        except ValidationError as error:
            first = error.errors(include_url=False, include_input=False)[0]
            raise ContractError(ReasonCode.INVALID_FIELD, f"pilot.json: {first['msg']}") from None
        if sha256_hex(self.regression) != self.spec.regression.sha256:
            raise ContractError(ReasonCode.IDENTITY_MISMATCH, "the regression test changed since it was frozen")
