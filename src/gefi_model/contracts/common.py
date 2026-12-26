"""Shared building blocks of the wire contracts."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.errors import ContractError, ReasonCode
from gefi_model.paths import MAX_PATH_LENGTH, PATH_PATTERN, normalize_path

REASON_CODE_PATTERN = r"^[a-z][a-z0-9_]{2,63}$(?!\n)"
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class CodedValueError(ValueError):
    """A validator failure that keeps its reason code through pydantic."""

    def __init__(self, code: ReasonCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def _path(value: str) -> str:
    try:
        return normalize_path(value)
    except ContractError as error:
        raise CodedValueError(ReasonCode.PATH_ESCAPE, error.message) from None


def _timestamp(value: str) -> str:
    try:
        parsed = datetime.strptime(value, _TIMESTAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        parsed = None
    if parsed is None or format_timestamp(parsed) != value:
        raise CodedValueError(ReasonCode.INVALID_TIMESTAMP, "timestamp must be UTC, YYYY-MM-DDTHH:MM:SSZ")
    return value


def format_timestamp(moment: datetime) -> str:
    """Format an aware datetime as a contract timestamp (UTC, whole seconds)."""
    if moment.tzinfo is None:
        raise ValueError("timestamp needs a time zone")
    return moment.astimezone(UTC).strftime(_TIMESTAMP_FORMAT)


def parse_timestamp(value: str) -> datetime:
    return datetime.strptime(value, _TIMESTAMP_FORMAT).replace(tzinfo=UTC)


GitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$(?!\n)", description="Full Git object ID.")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$(?!\n)", description="SHA-256, lower-case hex.")]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$(?!\n)")]
RepoName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$(?!\n)")]
RepoPath = Annotated[str, Field(min_length=1, max_length=MAX_PATH_LENGTH, pattern=PATH_PATTERN), AfterValidator(_path)]
Timestamp = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$(?!\n)"), AfterValidator(_timestamp)]
Code = Annotated[str, Field(pattern=REASON_CODE_PATTERN)]
ShortText = Annotated[str, Field(min_length=1, max_length=500)]
LongText = Annotated[str, Field(min_length=1, max_length=20_000)]
Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
Positive = Annotated[int, Field(ge=1, le=2**53 - 1)]


class Model(BaseModel):
    """Closed, strict, immutable value. Unknown keys and type coercion are refused."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        regex_engine="python-re",
        json_schema_serialization_defaults_required=True,
        ser_json_inf_nan="constants",
    )

    def to_wire(self) -> dict[str, Any]:
        """JSON value with every field present, including nulls."""
        value: dict[str, Any] = self.model_dump(mode="json")
        return value


class Contract(Model):
    """Top-level document. Subclasses declare `contract: Literal["gefi.model.<name>.v<N>"]`."""

    CONTRACT: ClassVar[str]

    def canonical(self) -> bytes:
        return canonical_bytes(self.to_wire())

    def digest(self) -> str:
        """SHA-256 of the canonical bytes. The document names its own contract, which separates domains."""
        return digest(self.to_wire())


class EvidenceClass(StrEnum):
    """How strong a result is. Never collapse these; see the programme epic."""

    PRODUCTION_MEASURED = "production_measured"
    REPRODUCED = "reproduced"
    SYNTHETIC_BENCHMARK = "synthetic_benchmark"
    DEMO = "demo"
    RESEARCH_ONLY = "research_only"
    SPECIFICATION_ONLY = "specification_only"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"


class Integration(StrEnum):
    """Whether real components produced a result. `mock` can never satisfy a qualification gate."""

    MOCK = "mock"
    INTEGRATED = "integrated"


class Capability(StrEnum):
    """Everything an agent can ask for. Push, merge, deploy, network and secrets are not expressible.

    The two `infra_` values cover reading and planning through a connector that has its own policy. Changing
    infrastructure has no value here, because a person approves each change at the connector.
    """

    REPO_READ = "repo_read"
    ISSUE_READ = "issue_read"
    KNOWLEDGE_READ = "knowledge_read"
    MODEL_INFER = "model_infer"
    PATCH_PROPOSE = "patch_propose"
    TEST_EXECUTE = "test_execute"
    REVIEW_WRITE = "review_write"
    INFRA_READ = "infra_read"
    INFRA_PLAN = "infra_plan"


class DataClass(StrEnum):
    PUBLIC = "public"
    SYNTHETIC = "synthetic"
    INTERNAL = "internal"
    RESTRICTED = "restricted"


class Principal(Model):
    """Who acted. Claimed identity only: authentication belongs to the caller that accepts the document."""

    kind: Literal["agent", "service", "human"]
    id: Identifier


class FailureReason(Model):
    """Explicit reason for any result that is not a success."""

    code: Code
    message: ShortText
    retryable: bool = False


class ResourceBudget(Model):
    """Upper bounds. The maxima here are absolute; policy normally sets lower ceilings."""

    wall_seconds: Annotated[int, Field(ge=1, le=86_400)]
    cpu_seconds: Annotated[int, Field(ge=1, le=345_600)]
    memory_mb: Annotated[int, Field(ge=1, le=131_072)]
    disk_mb: Annotated[int, Field(ge=0, le=262_144)]
    max_processes: Annotated[int, Field(ge=1, le=4_096)]
    output_bytes: Annotated[int, Field(ge=0, le=1_073_741_824)]
    tool_calls: Annotated[int, Field(ge=0, le=10_000)]
    model_tokens: Annotated[int, Field(ge=0, le=50_000_000)]
    max_attempts: Annotated[int, Field(ge=1, le=3)]
    cost_microusd: Annotated[int, Field(ge=0, le=1_000_000_000)] = 0

    def exceeded_by(self, other: ResourceBudget) -> list[str]:
        """Names of the fields in which `other` asks for more than this budget allows."""
        mine, theirs = self.to_wire(), other.to_wire()
        return [name for name, limit in mine.items() if theirs[name] > limit]


class ResourceUsage(Model):
    """Observed use. `null` means not measured, which is different from zero."""

    wall_ms: Count | None = None
    cpu_ms: Count | None = None
    peak_memory_mb: Count | None = None
    output_bytes: Count | None = None
    model_tokens: Count | None = None
    cost_microusd: Count | None = None


class Artifact(Model):
    name: Identifier
    sha256: Digest
    size_bytes: Count
    media_type: Annotated[str, Field(pattern=r"^[a-z0-9.+-]+/[a-z0-9.+-]+$(?!\n)", max_length=128)]


class ToolchainEntry(Model):
    name: Identifier
    version: Identifier
    digest: Digest | None = None


class ModelIdentity(Model):
    """Exact inference identity. Floating names such as `latest` are refused."""

    model_id: Identifier
    revision: Identifier
    weights_digest: Digest | None
    runtime: Identifier
    quantization: Identifier | None = None
    template_digest: Digest | None = None

    @model_validator(mode="after")
    def _pinned(self) -> Self:
        if self.revision.casefold() in {"latest", "main", "head", "master"}:
            raise CodedValueError(ReasonCode.INCONSISTENT_CONTRACT, "model revision is not pinned")
        return self


class TestOutcome(Model):
    __test__ = False  # not a pytest class

    test_id: Annotated[str, Field(min_length=1, max_length=500)]
    outcome: Literal["passed", "failed", "skipped", "not_run"]


def inconsistent(message: str) -> CodedValueError:
    return CodedValueError(ReasonCode.INCONSISTENT_CONTRACT, message)


def require_order(earlier: str, later: str, what: str) -> None:
    if later < earlier:  # fixed-width UTC strings order chronologically
        raise inconsistent(f"{what} ends before it starts")


def require_unique(values: Iterable[str], what: str) -> None:
    listed = list(values)
    if len(set(listed)) != len(listed):
        raise inconsistent(f"duplicate {what}")
