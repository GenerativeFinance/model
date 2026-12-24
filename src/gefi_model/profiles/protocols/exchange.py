"""One call to a protocol component, as recorded, and the review of it."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, Literal

from pydantic import Field

from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import Code, Digest, GitSha, Identifier, Model, Positive, ShortText

Verdict = Literal[
    "contradicted", "blocked", "refused_as_documented", "simulation_only", "stub_only", "conditional_bound_only",
    "numeric_statement_only",
]  # fmt: skip
Raw = Annotated[str, Field(max_length=100_000)]


class Operation(StrEnum):
    FL_CLIENT = "fl-client.run"
    FL_ROUND = "fl-coordinator.run-round"
    ACCOUNT = "privacy-accountant.account"
    RELEASE = "privacy-accountant.require-production-release"
    MASK = "secure-aggregation.mask"
    AGGREGATE = "secure-aggregation.aggregate"
    PROVE_STUB = "zk-prover.manifest"
    PROVE_FIXTURE = "zk-prover.fzknum-fixture"
    VERIFY_CLIENT = "zk-verifier.v1.client-update"
    VERIFY_AGGREGATION = "zk-verifier.v1.aggregation"
    VERIFY_NUMERIC = "zk-verifier.v2.numeric-statement"


class Claim(StrEnum):
    """What somebody says an exchange shows. A review supports one only if the verdict carries it."""

    REFUSED = "refused"
    SIMULATION_RAN = "simulation_ran"
    STUB_WRITTEN = "stub_manifest_written"
    BOUND_COMPUTED = "conditional_bound_computed"
    NUMERIC_VERIFIED = "numeric_statement_verified"
    CLIENT_UPDATE_PROVEN = "client_update_proven"
    AGGREGATION_PROVEN = "aggregation_proven"
    PRIVATE_FEDERATION = "private_federation"
    SECURE_AGGREGATION = "secure_aggregation"
    DIFFERENTIAL_PRIVACY = "differential_privacy"
    PRODUCTION_READY = "production_ready"


class CohortPolicy(Model):
    policy_id: Identifier
    minimum: Positive


class Trusted(Model):
    """What the authority says about the round. It never comes from the request, which is only a statement."""

    round_id: Identifier | None = None
    participants: tuple[Identifier, ...] = ()
    model_version_hash: Digest | None = None
    cohort_policy: CohortPolicy | None = None
    admission: Raw | None = Field(default=None, description="Expected context of an approved request, as JSON.")


class ProtocolExchange(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.protocol-exchange.v1"
    contract: Literal["gefi.model.protocol-exchange.v1"] = "gefi.model.protocol-exchange.v1"

    exchange_id: Identifier
    origin: Literal["captured", "synthetic"] = Field(
        description="Recorded from the real component, or written by hand."
    )
    source_revision: GitSha
    operation: Operation
    mode: Literal["simulation", "research", "production", "unstated"]
    trusted: Trusted = Trusted()
    request: Raw = Field(description="Body or arguments, as text, so that a malformed one can be recorded.")
    status: Annotated[int, Field(ge=0, le=599)] = Field(description="HTTP status, or a command's exit code.")
    response: Raw = Field(description="Body or standard output, as text.")
    log: Raw = ""
    claims: tuple[Claim, ...] = ()


class Step(Model):
    stage: Literal["contract", "mode", "trust", "backend", "response", "claims"]
    result: Literal["passed", "refused", "failed", "missing", "not_reached"]
    reason: Code | None = None
    detail: ShortText


class Outcome(Model):
    kind: Literal["accepted", "refused"]
    status: int
    code: Code | None = None


class ProtocolFinding(Model):
    code: Code
    detail: ShortText


class ProtocolReview(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.protocol-review.v1"
    contract: Literal["gefi.model.protocol-review.v1"] = "gefi.model.protocol-review.v1"

    exchange_id: Identifier
    exchange_digest: Digest
    table_digest: Digest
    verdict: Verdict
    expected: Outcome
    observed: Outcome
    path: tuple[Step, ...]
    findings: tuple[ProtocolFinding, ...]
    supported_claims: tuple[Claim, ...]
    not_established: Annotated[tuple[ShortText, ...], Field(min_length=1)]
    citations: Annotated[tuple[Identifier, ...], Field(min_length=1)] = Field(description="Rows of the source table.")
    integration: Integration
    qualifies: Literal[False] = Field(default=False, description="A review never qualifies a protocol.")
