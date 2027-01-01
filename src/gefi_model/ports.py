"""Boundaries between sessions. Implement a protocol in your own module; do not import another session's code.

Every implementation states whether it is a mock through `integration`. The controller copies that value into
receipts, so work done against a mock can never be mistaken for integrated qualification.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, runtime_checkable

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
from gefi_model.contracts.chart import ChartEvidence, ChartOrigin, ChartQuestion, ChartScope, ChartView, PinnedRecord
from gefi_model.contracts.chart_explanation import ChartExplanation, Clarification, Refusal
from gefi_model.contracts.common import Digest, Model, RepoPath, ShortText, Timestamp

if TYPE_CHECKING:
    from gefi_model.controller.chart_workflow import ChartRequest
    from gefi_model.controller.platform_read import (
        PlatformActor,
        PlatformGrant,
        PlatformReadRequest,
        PlatformSourceRead,
    )
    from gefi_model.controller.specialist_run import SpecialistRun, SpecialistTask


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


class RunGate(Protocol):
    """Session 4 (#24). Operating limits outside one task: machine time, tries, health and the emergency halt."""

    def start(self, task: Task, run_id: str, role: str, binding: str, wall_seconds: int) -> None:
        """Reserve the run, or raise. Nothing has started yet when it raises."""
        ...

    def finish(self, run_id: str, outcome: Literal["succeeded", "failed", "timed_out"], wall_ms: int | None) -> None:
        """Raise if the run was stopped meanwhile. Its result then does not count."""
        ...


class Infrastructure(Component, Protocol):
    """A connector for one profile and environment. It decides every call again under its own policy."""

    @property
    def profile(self) -> tuple[str, str]:
        """Project profile and environment."""
        ...

    def call(self, request: ToolRequest) -> ToolResult: ...


@dataclass(frozen=True)
class Specialist:
    """One specialist that a runtime can serve, and the most that one question to it can use."""

    specialist_id: str
    version: str
    area: str
    binding_digest: str
    model_tokens: int
    wall_seconds: int
    open_evaluations: tuple[str, ...] = ()


@dataclass(frozen=True)
class Assigned:
    """Which specialist a question is for. Without a `specialist_id` a person has to choose."""

    state: Literal["assigned", "clarify", "abstained"]
    why: str
    digest: str
    specialist_id: str | None = None
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True)
class SpecialistAnswer:
    """What one specialist said. `document` is the runtime's own sealed record, kept as it came."""

    request_id: str
    specialist_id: str
    version: str
    binding_digest: str
    state: Literal["completed", "proposed", "calculation", "abstained", "cancelled"]
    reasons: tuple[str, ...]
    model: ModelIdentity | None
    model_tokens: int
    integration: Integration
    document: bytes


@dataclass(frozen=True)
class SpecialistSource:
    source_id: str
    kind: str
    text: str
    data_class: str
    as_of: str | None = None
    optional: bool = False


@dataclass(frozen=True)
class SpecialistRequest:
    request_id: str
    specialist_id: str
    version: str
    project: str
    data_class: str
    text: str
    sources: tuple[SpecialistSource, ...]
    tools: tuple[str, ...]
    files: int | None
    """How many files the question is about, when the asker named them. It helps to tell how hard it is."""
    figure: bool
    """The answer is a financial figure. Only a registered calculation may give one."""
    author_weights: str | None
    """Weights of the model whose work the question is about, so that it does not judge itself."""


class Specialists(Component, Protocol):
    """Session 6's specialist runtime (#39). It proposes and drafts; it carries nothing out."""

    def offered(self) -> tuple[Specialist, ...]: ...

    def assign(self, text: str, paths: tuple[str, ...], permitted: frozenset[tuple[str, str]]) -> Assigned: ...

    def ask(self, request: SpecialistRequest, wanted: Callable[[], bool]) -> SpecialistAnswer:
        """`wanted` turns false when the answer is no longer needed. The runtime then stops."""
        ...


@dataclass(frozen=True)
class Pull:
    number: int
    branch: str
    base: str
    head_sha: str
    author: str
    body: str
    draft: bool
    paths: tuple[str, ...]


@dataclass(frozen=True)
class CommitInfo:
    author: str
    parent: str
    message: str


@dataclass(frozen=True)
class Seen[T]:
    """What one reading of a forge gave. A list that was not read to its end proves nothing, so then there is none."""

    items: tuple[T, ...]
    problem: str = ""
    """A stable code if the reading is not complete."""
    requests: int = 0


@dataclass(frozen=True)
class CheckRun:
    name: str
    status: Literal["pending", "passed", "failed", "skipped", "canceled", "unavailable"]
    log: bytes = b""
    """Untrusted output."""
    check_id: int = 0
    source: str = ""
    """Who reported it: `app:15368` for a check run, `account:41` for a commit status. A name anybody can choose."""
    commit_sha: str = ""
    workflow: str = ""
    """The path of the workflow file, only if the forge's own record of that workflow lists this check."""
    event: str = ""
    run_id: int = 0
    attempt: int = 0
    current: bool = True
    """False for a check of an earlier attempt, and for one that no job of its workflow made."""
    settled: bool = True
    """False while its workflow still runs: a job may be repeated there."""
    at: str = ""


@dataclass(frozen=True)
class PullReview:
    author: str
    verdict: Literal["approved", "changes_requested", "commented", "dismissed"]
    commit_sha: str
    text: str = ""
    """Untrusted words of a reviewer."""
    named: bool = False
    """Whether an owner named this person as a reviewer. Anybody can review in a public repository, and so can a bot."""
    reviewer_id: int = 0
    """The number of the account. A login can change hands."""
    review_id: int = 0
    at: str = ""


@dataclass(frozen=True)
class PullState:
    """Where one pull request stands right now."""

    open: bool
    branch: str
    base: str
    head_sha: str


class Forge(Component, Protocol):
    """What the supervised workflow may do at a code host. Merging, approving, marking ready, deleting and rewriting
    history have no method here."""

    @property
    def identity(self) -> str:
        """The name under which this forge writes."""
        ...

    @property
    def base_branch(self) -> str:
        """The only branch that a draft of this forge may ask to join."""
        ...

    def head(self, repo: str, branch: str) -> str | None: ...

    def branches(self, repo: str) -> tuple[tuple[str, str], ...]:
        """Name and commit of every branch of this workflow, so that one left behind by a crash is found."""
        ...

    def commit_info(self, repo: str, commit_sha: str) -> CommitInfo: ...

    def contains(self, repo: str, commit_sha: str, base_sha: str, patch: bytes) -> bool:
        """Whether the files of this commit are exactly those of `base_sha` with `patch`. Author and message are text
        that others can write too."""
        ...

    def pulls(self, repo: str) -> tuple[Pull, ...]:
        """Every open pull request, or an error. A partial list could hide a duplicate."""
        ...

    def comments(self, repo: str, number: int) -> tuple[str, ...]:
        """Bodies of the comments that `identity` wrote."""
        ...

    def pull_state(self, repo: str, number: int) -> PullState:
        """Read it again, after the identity of the repository."""
        ...

    def checks(self, repo: str, commit_sha: str) -> Seen[CheckRun]:
        """Every check of this commit, also the skipped, repeated and canceled ones."""
        ...

    def reviews(self, repo: str, number: int) -> Seen[PullReview]: ...

    def create_branch(
        self, repo: str, branch: str, commit_sha: str, still_allowed: Callable[[], object] = lambda: None
    ) -> None:
        """Refuse if the branch exists."""
        ...

    def commit(
        self,
        repo: str,
        branch: str,
        parent: str,
        base_sha: str,
        patch: bytes,
        message: str,
        still_allowed: Callable[[], object] = lambda: None,
    ) -> str:
        """Add one commit whose files are `base_sha` with `patch`, only if the branch still points to `parent`.

        `still_allowed` runs immediately before each mutation and raises if permission ended meanwhile."""
        ...

    def open_draft(
        self,
        repo: str,
        branch: str,
        base: str,
        title: str,
        body: str,
        still_allowed: Callable[[], object] = lambda: None,
    ) -> int:
        """Refuse if this branch already has an open pull request."""
        ...

    def comment(
        self, repo: str, number: int, body: str, still_allowed: Callable[[], object] = lambda: None
    ) -> None: ...


ChartIntent = Literal["describe", "compare", "interpret", "scenario", "forecast", "other"]


@dataclass(frozen=True)
class ChartActor:
    """Authenticated session identity supplied by the host, separate from the request body."""

    tenant: str
    principal: str
    purpose: str


@dataclass(frozen=True)
class ChartAccess:
    scope: ChartScope
    origin: ChartOrigin
    view: PinnedRecord
    expires_at: Timestamp


@dataclass(frozen=True)
class ChartGrant(ChartAccess):
    evidence_digest: str


@dataclass(frozen=True)
class NoChart(ChartAccess):
    """The source explicitly records no chart for this authorized model and view."""


@dataclass(frozen=True)
class ChartInput:
    view: ChartView
    evidence: ChartEvidence
    saved_run: tuple[SpecialistTask, SpecialistRun] | None = None


@dataclass(frozen=True)
class ChartPlan:
    """A read-only proposal to be checked by the independent verification adapter."""

    question_digest: str
    intent: ChartIntent
    proposal: bytes


@dataclass(frozen=True)
class ChartProof:
    explanation: ChartExplanation
    calculations: frozenset[str] = frozenset()


class ChartPorts(Protocol):
    """Trusted adapters. Use the same deadline for all calls, including current-authority reads."""

    def authorize(self, actor: ChartActor, request: ChartRequest, *, deadline: float) -> ChartGrant | NoChart | None:
        """Resolve current rights and revision pins. None is a denial with no accessible resource identity."""
        ...

    def read(self, grant: ChartGrant, *, deadline: float) -> ChartInput:
        """Resolve an authorized recording or exact saved run. Never substitute another source."""
        ...

    def route(
        self, question: ChartQuestion, source: ChartInput, *, deadline: float
    ) -> ChartPlan | Clarification | Refusal:
        """Route inside the selected window; never grant a calculation or a forecast."""
        ...

    def verify(self, question: ChartQuestion, source: ChartInput, plan: ChartPlan, *, deadline: float) -> ChartProof:
        """Produce independently checked claims and receipt subjects. No unverified model prose."""
        ...


class PlatformReadPorts(Protocol):
    """Host adapters for the platform read envelope. Keep credentials and consent outside the request body.

    Authorize the exact actor, project, operation and subject. Advance the revision whenever consent, source
    bindings or evaluation authority change. An unchanged grant must preserve its expiry. Each operation
    respects the same monotonic deadline. Reads return scoped, verified, rendering-safe results only.
    """

    def authorize(
        self, actor: PlatformActor, request: PlatformReadRequest, *, deadline: float
    ) -> PlatformGrant | None: ...

    def read(
        self, grant: PlatformGrant, request: PlatformReadRequest, *, deadline: float
    ) -> PlatformSourceRead | None: ...
