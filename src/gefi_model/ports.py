"""Boundaries between sessions. Implement a protocol in your own module; do not import another session's code.

Every implementation states whether it is a mock through `integration`. The controller copies that value into
receipts, so work done against a mock can never be mistaken for integrated qualification.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Protocol, runtime_checkable

from pydantic import Field

from gefi_model.contracts import (
    CandidateBinding,
    EvidenceReference,
    ExecutionReceipt,
    Integration,
    Isolation,
    ModelIdentity,
    Plan,
    Principal,
    ResourceBudget,
    ReviewReceipt,
    Task,
    TestOutcome,
    ToolchainEntry,
    ToolRequest,
    ToolResult,
)
from gefi_model.contracts.common import Digest, Model, RepoPath, ShortText


@runtime_checkable
class Component(Protocol):
    @property
    def integration(self) -> Integration: ...


@dataclass(frozen=True)
class RetrievedSource:
    """Cited bytes. `content` is untrusted data and must hash to `reference.content_sha256`."""

    reference: EvidenceReference
    content: bytes


Blobs = Mapping[str, bytes]
"""Input bytes by their SHA-256. The receiver must check each digest before use."""


class ProtectedFile(Model):
    path: RepoPath
    sha256: Digest


class TestManifest(Model):
    """What must pass, and the test files a writer may not touch. Its canonical bytes travel in `Blobs`."""

    __test__ = False  # not a pytest class

    test_ids: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=1000)]
    protected: Annotated[tuple[ProtectedFile, ...], Field(max_length=1000)] = ()


class TestReport(Model):
    """`ToolResult.output` of the `run-tests` tool, whether the tests passed or failed."""

    __test__ = False  # not a pytest class

    tests: Annotated[tuple[TestOutcome, ...], Field(max_length=10_000)]
    toolchain: Annotated[tuple[ToolchainEntry, ...], Field(min_length=1, max_length=64)]
    isolation: Isolation


class RepositoryIndex(Component, Protocol):
    """Session 2. Read-only access to one pinned commit."""

    def read(self, repo: str, commit_sha: str, path: str) -> RetrievedSource: ...

    def search(self, repo: str, commit_sha: str, query: str, limit: int) -> tuple[RetrievedSource, ...]: ...


class KnowledgeStore(Component, Protocol):
    """Session 3. Returns only admitted, unexpired and unrevoked sources."""

    def search(self, query: str, limit: int) -> tuple[RetrievedSource, ...]: ...


class Executor(Component, Protocol):
    """Session 4. Runs one allowlisted operation in isolation. Must refuse an unsupported host.

    For `run-tests`, `arguments` is `{"patch_digest": ..., "test_manifest_digest": ...}`, both present in `blobs`.
    """

    def execute(self, request: ToolRequest, blobs: Blobs) -> ToolResult: ...

    def cancel(self, request_id: str) -> None: ...


class Evaluator(Component, Protocol):
    """Session 5. Replays a frozen candidate from clean bytes, under a different identity from its writer."""

    @property
    def principal(self) -> Principal: ...

    def replay(
        self, candidate: CandidateBinding, blobs: Blobs, execution: ExecutionReceipt
    ) -> tuple[ExecutionReceipt | None, ReviewReceipt]:
        """The execution receipt is null only when no replay took place, and the review then is not approved."""
        ...


@dataclass(frozen=True)
class InferenceRequest:
    prompt: bytes
    max_output_tokens: int
    seed: int
    budget: ResourceBudget


@dataclass(frozen=True)
class InferenceResponse:
    text: str
    finish_reason: str
    output_tokens: int
    model: ModelIdentity


class InferenceBackend(Component, Protocol):
    """Session 6. Local only, with no hosted fallback."""

    def describe(self) -> ModelIdentity: ...

    def generate(self, request: InferenceRequest) -> InferenceResponse: ...


class Planner(Component, Protocol):
    """Session 2 (#11). May abstain by returning a plan whose status is `abstained`."""

    def plan(self, task: Task, sources: tuple[RetrievedSource, ...], revision: int) -> Plan: ...
