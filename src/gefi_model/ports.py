"""Boundaries between sessions. Implement a protocol in your own module; do not import another session's code.

Every implementation states whether it is a mock through `integration`. The controller copies that value into
receipts, so work done against a mock can never be mistaken for integrated qualification.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from gefi_model.contracts import (
    CandidateBinding,
    EvidenceReference,
    ExecutionReceipt,
    Integration,
    ModelIdentity,
    Plan,
    ResourceBudget,
    ReviewReceipt,
    Task,
    ToolRequest,
    ToolResult,
)


@runtime_checkable
class Component(Protocol):
    @property
    def integration(self) -> Integration: ...


@dataclass(frozen=True)
class RetrievedSource:
    """Cited bytes. `content` is untrusted data and must hash to `reference.content_sha256`."""

    reference: EvidenceReference
    content: bytes


class RepositoryIndex(Component, Protocol):
    """Session 2. Read-only access to one pinned commit."""

    def read(self, repo: str, commit_sha: str, path: str) -> RetrievedSource: ...

    def search(self, repo: str, commit_sha: str, query: str, limit: int) -> tuple[RetrievedSource, ...]: ...


class KnowledgeStore(Component, Protocol):
    """Session 3. Returns only admitted, unexpired and unrevoked sources."""

    def search(self, query: str, limit: int) -> tuple[RetrievedSource, ...]: ...


class Executor(Component, Protocol):
    """Session 4. Runs one allowlisted operation in isolation. Must refuse an unsupported host."""

    def execute(self, request: ToolRequest) -> ToolResult: ...

    def cancel(self, request_id: str) -> None: ...


class Evaluator(Component, Protocol):
    """Session 5. Replays a frozen candidate from clean bytes, under a different identity from its writer."""

    def replay(
        self, candidate: CandidateBinding, patch: bytes, execution: ExecutionReceipt
    ) -> tuple[ExecutionReceipt, ReviewReceipt]: ...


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
