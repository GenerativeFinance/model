"""Grant.v1 and Approval.v1: closed documents, hard ceilings, role separation.

A grant is what a task, a plan and a `ToolRequest` are not: authority. Those documents state what is wanted. A signed
grant that the ledger holds states what is allowed, to whom, on which commit and until when.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import AfterValidator, Field, ValidationError, model_validator

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts import Capability, Contract, Principal, ResourceBudget, parse_timestamp
from gefi_model.contracts.common import Digest, GitSha, Identifier, Model, Positive, Timestamp
from gefi_model.policy.common import MAX_PATH, Denied, covers_protected, path_key

MAX_GRANT_SECONDS = 8 * 3600
MAX_APPROVAL_SECONDS = 3600
MAX_SCOPES = 128
RESEARCH_SCOPE_PATH = "policy/.financial-research-authority"
GRANTABLE = (Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE)

# No signature raises these. They sit below the maxima in the shared contract.
CEILING = ResourceBudget(
    wall_seconds=900,
    cpu_seconds=1_800,
    memory_mb=8_192,
    disk_mb=8_192,
    max_processes=256,
    output_bytes=1024 * 1024,
    tool_calls=256,
    model_tokens=1_000_000,
    max_attempts=3,
    cost_microusd=0,
)

GrantPath = Annotated[str, Field(min_length=1, max_length=MAX_PATH), AfterValidator(path_key)]


def _sorted_unique(values: tuple[str, ...]) -> tuple[str, ...]:
    if list(values) != sorted(set(values)):
        raise Denied("grant_malformed")
    return values


Paths = Annotated[tuple[GrantPath, ...], Field(max_length=MAX_SCOPES), AfterValidator(_sorted_unique)]
Names = Annotated[tuple[Identifier, ...], Field(max_length=32), AfterValidator(_sorted_unique)]


class GrantLimits(Model):
    """Byte and file limits that `ResourceBudget` does not have."""

    read_bytes: Annotated[int, Field(ge=0, le=4 * 1024 * 1024)]
    proposal_bytes: Annotated[int, Field(ge=0, le=256 * 1024)]
    proposal_files: Annotated[int, Field(ge=0, le=64)]
    artifact_bytes: Annotated[int, Field(ge=0, le=16 * 1024 * 1024)]
    artifact_files: Annotated[int, Field(ge=0, le=256)]


class Grant(Contract):
    """Authority for one principal in one session, on one task, at one commit."""

    CONTRACT: ClassVar[str] = "gefi.model.grant.v1"
    contract: Literal["gefi.model.grant.v1"] = "gefi.model.grant.v1"

    grant_id: Identifier
    task_id: Identifier
    task_digest: Digest
    principal: Principal
    session: Identifier
    repo: Literal["GenerativeFinance/model", "GenerativeFinance/gefi"]
    base_sha: GitSha
    capabilities: Annotated[tuple[Capability, ...], Field(min_length=1, max_length=len(GRANTABLE))]
    read_paths: Paths
    write_paths: Paths = Field(description="Paths a proposal may change. A proposal is inert bytes in the ledger.")
    commands: Names = Field(description="Ids in the runner's catalogue. Never a command line.")
    network: Literal["denied"] = Field(description="There is no value that allows a connection.")
    budget: ResourceBudget
    limits: GrantLimits
    not_before: Timestamp
    expires_at: Timestamp
    policy_epoch: Positive
    reviewers: Names = Field(description="Reviewer identities whose approval may release a run.")

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        if any(item not in GRANTABLE for item in self.capabilities):
            raise Denied("operation_denied")
        _sorted_unique(tuple(self.capabilities))
        if any(covers_protected(scope, self.repo) for scope in self.write_paths):
            raise Denied("path_protected")
        for capability, scope in zip(GRANTABLE, (self.read_paths, self.write_paths, self.commands), strict=True):
            if (capability in self.capabilities) != bool(scope):
                raise Denied("grant_malformed")
        if self.commands and not self.reviewers:
            raise Denied("grant_malformed")
        if CEILING.exceeded_by(self.budget):
            raise Denied("count_out_of_range")
        _window(self.not_before, self.expires_at, MAX_GRANT_SECONDS)
        if self.principal.id.casefold() in {name.casefold() for name in self.reviewers}:
            raise Denied("role_separation_violated")
        return self


class Approval(Contract):
    """One reviewer's release of one exact run. The ledger spends it once."""

    CONTRACT: ClassVar[str] = "gefi.model.approval.v1"
    contract: Literal["gefi.model.approval.v1"] = "gefi.model.approval.v1"

    approval_id: Identifier
    grant_digest: Digest
    capability: Literal["test_execute"]
    subject_digest: Digest = Field(description="`run_subject` of the approved run.")
    policy_epoch: Positive
    issued_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        _window(self.issued_at, self.expires_at, MAX_APPROVAL_SECONDS)
        return self


def _window(start: str, end: str, longest: int) -> None:
    if not 0 < (parse_timestamp(end) - parse_timestamp(start)).total_seconds() <= longest:
        raise Denied("count_out_of_range")


_BY_FIELD = {
    "repo": "repository_denied",
    "network": "network_permission_unsupported",
    "capabilities": "operation_denied",
    "budget": "count_out_of_range",
    "limits": "count_out_of_range",
    "policy_epoch": "count_out_of_range",
    "read_paths": "path_malformed",
    "write_paths": "path_malformed",
}
_TIMES = {"not_before", "issued_at", "expires_at"}
_SHAPE = {"missing", "extra_forbidden", "tuple_type", "model_type", "too_long", "too_short"}


def parse_as[T: Contract](kind: type[T], value: object, malformed: str) -> T:
    """Validate a decoded document. Every failure becomes one registered reason; no input text is echoed."""
    raw = canonical_bytes(value)
    try:
        parsed = kind.model_validate_json(raw)
    except ValidationError as failure:
        first: Any = failure.errors(include_url=False, include_input=False)[0]
        code = malformed
        if first["type"] not in _SHAPE and first["loc"]:
            code = _BY_FIELD.get(first["loc"][0], malformed)
            if first["type"] == "string_pattern_mismatch" and first["loc"][0] not in _TIMES and code == malformed:
                code = "identity_malformed"
        raise Denied(code) from None
    if parsed.canonical() != raw:  # A field was left to its default.
        raise Denied(malformed)
    return parsed


def parse_grant(value: object, issuer: str) -> Grant:
    grant = parse_as(Grant, value, "grant_malformed")
    if issuer.casefold() in {grant.principal.id.casefold(), *(name.casefold() for name in grant.reviewers)}:
        raise Denied("role_separation_violated")
    return grant


def run_subject(
    grant_digest: str, candidate_digest: str, test_manifest_digest: str, command: str, command_digest: str
) -> str:
    """What a reviewer approves: these bytes, on this base, against these tests, under this command definition."""
    return digest(
        {
            "contract": "gefi.model.run-subject.v1",
            "grant_digest": grant_digest,
            "candidate_digest": candidate_digest,
            "test_manifest_digest": test_manifest_digest,
            "command": command,
            "command_digest": command_digest,
        }
    )
