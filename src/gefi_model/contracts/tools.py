"""ToolRequest.v1 and ToolResult.v1."""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import canonical_bytes
from gefi_model.contracts.common import (
    Artifact,
    Capability,
    Contract,
    Digest,
    FailureReason,
    GitSha,
    Identifier,
    Integration,
    Positive,
    Principal,
    RepoPath,
    ResourceBudget,
    ResourceUsage,
    Timestamp,
    inconsistent,
    require_order,
    require_unique,
)
from gefi_model.contracts.evidence import EvidenceReference
from gefi_model.errors import ContractError

MAX_INLINE_BYTES = 256 * 1024
JsonObject = dict[str, Any]


def _inline(value: JsonObject, what: str) -> None:
    try:
        size = len(canonical_bytes(value))
    except ContractError as error:
        raise inconsistent(f"{what}: {error.message}") from None
    if size > MAX_INLINE_BYTES:
        raise inconsistent(f"{what} is larger than {MAX_INLINE_BYTES} bytes; use an artifact")


class ToolRequest(Contract):
    """One typed operation. `idempotency_key` names the logical operation across retries."""

    CONTRACT: ClassVar[str] = "gefi.model.tool-request.v1"
    contract: Literal["gefi.model.tool-request.v1"] = "gefi.model.tool-request.v1"

    request_id: Identifier
    idempotency_key: Digest
    task_id: Identifier
    task_digest: Digest
    plan_digest: Digest
    step_id: Identifier
    base_sha: GitSha
    attempt: Positive
    fencing_token: Positive = Field(description="Lease generation. Executors refuse a lower value.")
    principal: Principal
    tool: Identifier
    tool_version: Identifier
    capability: Capability
    arguments: JsonObject = Field(description="Validated by the tool. Never a shell string.")
    read_paths: Annotated[tuple[RepoPath, ...], Field(max_length=1024)] = ()
    write_paths: Annotated[tuple[RepoPath, ...], Field(max_length=256)] = ()
    budget: ResourceBudget
    issued_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _inline(self.arguments, "arguments")
        require_order(self.issued_at, self.expires_at, "request")
        require_unique(self.write_paths, "write path")
        if self.write_paths and self.capability is not Capability.PATCH_PROPOSE:
            raise inconsistent("only patch_propose may name write paths")
        return self


class ToolResult(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.tool-result.v1"
    contract: Literal["gefi.model.tool-result.v1"] = "gefi.model.tool-result.v1"

    request_id: Identifier
    request_digest: Digest
    status: Literal["succeeded", "failed", "refused", "timed_out", "cancelled", "unavailable"]
    failure: FailureReason | None = None
    exit_code: Annotated[int, Field(ge=-255, le=255)] | None = None
    output: JsonObject = Field(default_factory=dict)
    truncated: bool = False
    artifacts: Annotated[tuple[Artifact, ...], Field(max_length=256)] = ()
    evidence: Annotated[tuple[EvidenceReference, ...], Field(max_length=256)] = ()
    usage: ResourceUsage
    integration: Integration
    started_at: Timestamp
    finished_at: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.status == "succeeded") != (self.failure is None):
            raise inconsistent("failure is required exactly when the status is not succeeded")
        if self.status == "succeeded" and self.exit_code not in (None, 0):
            raise inconsistent("a succeeded result cannot carry a non-zero exit code")
        _inline(self.output, "output")
        require_unique([a.name for a in self.artifacts], "artifact name")
        require_order(self.started_at, self.finished_at, "result")
        return self
