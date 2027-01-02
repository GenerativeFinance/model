"""The engineering controller.

It moves a task through the state machine, one committed event at a time. Rules that hold throughout:

* An operation is recorded as started before it runs. After a crash it is marked interrupted and never run again under
  the same key. A retry is a new, counted attempt with a new proposal.
* A writer needs a live lease with the current fencing token at every step, including when a result comes back.
* A result, review or approval counts only for the exact task, plan, base, patch and tests it names.
* Nothing here can write to GitHub.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.config import Settings
from gefi_model.contracts import (
    CandidateBinding,
    Capability,
    Contract,
    ContractRegistry,
    EvidenceClass,
    ExecutionReceipt,
    FailureReason,
    GitHubLocator,
    Integration,
    Isolation,
    ModelIdentity,
    Plan,
    PlanStep,
    Principal,
    ResourceUsage,
    ReviewReceipt,
    Task,
    ToolchainEntry,
    ToolRequest,
    ToolResult,
    format_timestamp,
    parse_timestamp,
)
from gefi_model.contracts.registry import CORE_CONTRACTS
from gefi_model.controller import workflow as workflows
from gefi_model.controller.documents import (
    CONTROLLER_CONTRACTS,
    Authorization,
    Decision,
    Feedback,
    Proposal,
    ReviewPacket,
    SpecialistRoster,
)
from gefi_model.controller.independence import IndependenceAnswer, IndependenceSource, ask, objections
from gefi_model.controller.journal import Journal, Transaction
from gefi_model.controller.patch import check_patch
from gefi_model.controller.roles import check_roles, select_writer
from gefi_model.controller.states import ACTIVE, Event, State, next_state
from gefi_model.controller.team import drop_questions, require_clear, require_settled, require_writer, roster
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.paths import any_overlap
from gefi_model.policy.checks import check_plan, check_request, check_result, check_review, check_task
from gefi_model.ports import Blobs, Evaluator, Executor, Planner, RetrievedSource, RunGate, TestManifest, TestReport

SERVICE = Principal(kind="service", id="gefi-controller")
MAX_APPROVAL_SECONDS = 86_400
GRACE_SECONDS = 30
_LEASABLE = frozenset({State.AUTHORIZED, State.PROPOSED, State.TESTED, State.REVIEWED, State.AWAITING_HUMAN})
_CANDIDATE_COLUMNS = ("proposal_digest", "execution_digest", "review_digest", "packet_digest")


@dataclass(frozen=True)
class Lease:
    """Proof of the exclusive right to write. The token is checked on every use."""

    task_id: str
    holder: Principal
    token: int
    expires_at: str


@dataclass(frozen=True)
class Provenance:
    """How a patch was produced. No model means a person or a fixture wrote it."""

    integration: Integration
    model: ModelIdentity | None = None
    prompt_digest: str | None = None
    exposed_to_fix: bool = False


@dataclass(frozen=True)
class TaskView:
    task_id: str
    state: State
    attempt: int
    integration: Integration
    plan_digest: str | None
    manifest_digest: str | None
    packet_digest: str | None
    failure_code: str | None


def _holder(principal: Principal) -> str:
    return f"{principal.kind}|{principal.id}"


def _failure(error: GefiModelError) -> FailureReason:
    return FailureReason(code=error.code, message=error.message[:500])


class Controller:
    def __init__(
        self,
        journal: Journal,
        settings: Settings,
        *,
        operators: frozenset[str],
        gate: RunGate | None = None,
        fault: Callable[[str], None] = lambda point: None,
        specialists: SpecialistRoster | None = None,
        independence: IndependenceSource | None = None,
    ) -> None:
        self._journal = journal
        self._settings = settings
        self._operators = operators
        self._gate = gate
        self._fault = fault  # Tests raise from here to simulate a crash at a named point.
        self._specialists = specialists or roster()
        self._independence = independence
        self._registry = ContractRegistry((*CORE_CONTRACTS, *CONTROLLER_CONTRACTS, IndependenceAnswer))

    # Reading -----------------------------------------------------------------------------------------------------

    def view(self, task_id: str) -> TaskView:
        with self._journal.transaction() as tx:
            return self._view(self._row(tx, task_id))

    def tasks(self) -> tuple[TaskView, ...]:
        with self._journal.transaction() as tx:
            return tuple(self._view(row) for row in tx.sql.execute("SELECT * FROM tasks ORDER BY task_id"))

    def packet(self, task_id: str) -> tuple[ReviewPacket, bytes]:
        """The review packet and the exact patch it describes."""
        with self._journal.transaction() as tx:
            row = self._row(tx, task_id)
            if row["packet_digest"] is None:
                raise GefiModelError(ReasonCode.NOT_FOUND, "the task has no review packet")
            packet = self._load(tx, ReviewPacket, row["packet_digest"])
            return packet, tx.get(packet.proposal.candidate.patch_digest)

    # Intake and planning -----------------------------------------------------------------------------------------

    def submit(self, task: Task, snapshot: Contract | None = None) -> TaskView:
        """Record a task. Submitting the same document again changes nothing; a different one is refused."""
        with self._journal.transaction() as tx:
            row = tx.sql.execute("SELECT * FROM tasks WHERE task_id = ?", (task.task_id,)).fetchone()
            if row is not None:
                if row["task_digest"] != task.digest():
                    raise PolicyError(ReasonCode.CONFLICT, "another task already has this task_id")
                if snapshot is not None and snapshot.digest() != row["snapshot_digest"]:
                    raise PolicyError(ReasonCode.CONFLICT, "this task already records another intake snapshot")
                return self._view(row)
            self._submit(tx, task, snapshot)
            self._fault("before-commit:submit")
            return self._view(self._row(tx, task.task_id))

    def _submit(self, tx: Transaction, task: Task, snapshot: Contract | None, schedule: str | None = None) -> None:
        check_task(task, self._settings, tx.moment)
        identity = tx.put(task.canonical())
        tx.sql.execute(
            "INSERT INTO tasks (task_id, repo, task_digest, state, expires_at, snapshot_digest)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                task.task_id, task.repo.casefold(), identity, State.RECEIVED,
                int(parse_timestamp(task.expires_at).timestamp()), tx.put(snapshot.canonical()) if snapshot else None,
            ),
        )  # fmt: skip
        refs = [identity] if schedule is None else [identity, schedule]
        self._record(tx, task.task_id, "submit", None, State.RECEIVED, 0, task.requested_by, refs)

    def submit_workflow(
        self, items: tuple[workflows.WorkItem, ...], budget: workflows.WorkflowBudget, operator: Principal
    ) -> workflows.WorkflowView:
        """Atomically register a scoped repair graph. This does not authorize or execute its members."""
        self._require_operator(operator)
        schedule = workflows.build(items, budget, operator)
        raw = canonical_bytes(schedule.to_wire())
        identity = sha256_hex(raw)
        by_id = {item.task.task_id: item for item in items}
        with self._journal.transaction() as tx:
            self._sweep(tx)
            present = [
                member.task_id
                for member in schedule.members
                if tx.sql.execute("SELECT 1 FROM tasks WHERE task_id = ?", (member.task_id,)).fetchone()
            ]
            if present:
                if len(present) != len(items) or any(workflows.binding(tx, task) != identity for task in present):
                    raise PolicyError(ReasonCode.CONFLICT, "a task already belongs to another submission")
                return workflows.read(tx, identity, workflows.load(tx, identity))
            self._check_workflow_conflicts(tx, schedule, items)
            tx.put(raw)
            for entry in schedule.members:
                item = by_id[entry.task_id]
                self._submit(tx, item.task, item.snapshot, identity)
            self._fault("before-commit:workflow")
            return workflows.read(tx, identity, schedule)

    def workflow(self, identity: str) -> workflows.WorkflowView:
        """Read the scheduling projection from one journal snapshot, applying regular task expiries first."""
        with self._journal.transaction() as tx:
            if tx.sql.execute("SELECT 1 FROM documents WHERE digest = ?", (identity,)).fetchone() is None:
                raise GefiModelError(ReasonCode.NOT_FOUND, "no such workflow")
            self._sweep(tx)
            return workflows.read(tx, identity, workflows.load(tx, identity))

    def _check_workflow_conflicts(
        self, tx: Transaction, schedule: workflows.Schedule, items: tuple[workflows.WorkItem, ...]
    ) -> None:
        paths = [path for item in items for path in item.task.allowed_paths]
        issues = {item.snapshot.issue for item in items if item.snapshot is not None}
        for row in tx.sql.execute("SELECT task_id, task_digest, state FROM tasks WHERE repo = ?", (schedule.repo,)):
            if State(row["state"]) not in ACTIVE:
                continue
            other = self._load(tx, Task, row["task_digest"])
            shared_issue = any(
                isinstance(source.locator, GitHubLocator) and source.locator.item == "issue"
                and source.locator.repo.casefold() == schedule.repo and source.locator.number in issues
                for source in other.sources
            )  # fmt: skip
            if shared_issue or (
                Capability.PATCH_PROPOSE in other.capabilities and any_overlap(other.allowed_paths, paths)
            ):
                raise PolicyError(
                    "workflow_active_work", "an active task already covers this issue or path",
                    detail={"task_id": row["task_id"]},
                )  # fmt: skip

    def scope(self, task_id: str) -> TaskView:
        """Confirm limits and that exactly one specialist can own the work."""
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            task = self._load(tx, Task, row["task_digest"])
            receipts, mock = self._prerequisites(tx, row)
            refs = [task.digest(), *receipts]
            if self._repeated(tx, row, Event.SCOPE, SERVICE, refs):
                return self._view(row)
            check_task(task, self._settings, tx.moment)
            if Capability.PATCH_PROPOSE in task.capabilities:
                select_writer(task)
            return self._apply(tx, row, Event.SCOPE, SERVICE, refs, mock=int(bool(row["mock"]) or mock))

    def _prerequisites(self, tx: Transaction, row: sqlite3.Row) -> tuple[tuple[str, ...], bool]:
        if (identity := workflows.binding(tx, row["task_id"])) is None:
            return (), False
        schedule = workflows.load(tx, identity)
        current = workflows.rows(tx, identity, schedule)
        member = next((entry for entry in schedule.members if entry.task_id == row["task_id"]), None)
        if member is None:
            raise GefiModelError("journal_corrupt", "a task is absent from the schedule it names")
        if waiting := [name for name in member.after if current[name]["state"] != State.ACCEPTED]:
            raise PolicyError(
                "workflow_dependency_pending", "a prerequisite has no accepted packet",
                detail={"tasks": waiting},
            )  # fmt: skip
        receipts = []
        mock = False
        for name in member.after:
            parent = current[name]
            if (decision_digest := parent["decision_digest"]) is None:
                raise GefiModelError("journal_corrupt", "an accepted prerequisite lacks its decision")
            decision = self._load(tx, Decision, decision_digest)
            if (decision.task_id, decision.packet_digest, decision.verdict, decision.candidate.base_sha) != (
                name, parent["packet_digest"], "accepted", schedule.base_sha
            ):  # fmt: skip
                raise GefiModelError(
                    "journal_corrupt", "a prerequisite decision does not bind its exact reviewed packet"
                )
            mock = mock or decision.integration is not Integration.INTEGRATED
            receipts.append(decision_digest)
        return tuple(receipts), mock

    def plan(
        self, task_id: str, planner: Planner, manifest: TestManifest, sources: tuple[RetrievedSource, ...] = ()
    ) -> TaskView:
        """Ask for a plan and keep it if it stays within the task. Planning reads only, so it may safely repeat."""
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            next_state(State(row["state"]), Event.PLAN, SERVICE)
            task = self._load(tx, Task, row["task_digest"])
            before = row["plan_digest"]
            revision = self._load(tx, Plan, before).revision + 1 if before else 1
        for source in sources:
            if sha256_hex(source.content) != source.reference.content_sha256:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "a source does not match its citation")
        plan = planner.plan(task, sources, revision)
        check_plan(plan, task)
        if plan.status == "ready":
            check_roles(plan, task)
            wanted = {c.test_id for c in task.acceptance if c.test_id is not None}
            if set(plan.test_ids) != set(manifest.test_ids) or not wanted <= set(manifest.test_ids):
                raise PolicyError("test_manifest_mismatch", "task, plan and manifest name different tests")
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            if row["plan_digest"] != before:
                raise PolicyError(ReasonCode.CONFLICT, "another plan was recorded meanwhile")
            plan_digest = tx.put(plan.canonical())
            if plan.failure is not None:
                self._record(
                    tx, task_id, "plan_abstained", row["state"], row["state"], row["attempt"], SERVICE,
                    [plan_digest], failure=plan.failure,
                )  # fmt: skip
                return self._view(row)
            # A new plan may name other paths, so an older lease no longer fits.
            tx.sql.execute("DELETE FROM leases WHERE task_id = ?", (task_id,))
            return self._apply(
                tx, row, Event.PLAN, SERVICE, [plan_digest],
                plan_digest=plan_digest, manifest_digest=tx.put(canonical_bytes(manifest.to_wire())),
                authorization_digest=None, mock=self._mock(row, planner.integration),
            )  # fmt: skip

    def authorize(
        self,
        task_id: str,
        operator: Principal,
        plan_digest: str,
        manifest_digest: str,
        seconds: int = 3600,
        model: ModelIdentity | None = None,
    ) -> TaskView:
        """An operator permits work on the exact plan and tests they were shown, and at most one model for it."""
        self._require_operator(operator)
        if not 0 < seconds <= MAX_APPROVAL_SECONDS:
            raise PolicyError(ReasonCode.INVALID_FIELD, "an authorization lasts at most one day")
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            next_state(State(row["state"]), Event.AUTHORIZE, operator)
            if (plan_digest, manifest_digest) != (row["plan_digest"], row["manifest_digest"]):
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the plan or tests changed since they were shown")
            task = self._load(tx, Task, row["task_digest"])
            document = Authorization(
                task_id=task_id,
                task_digest=row["task_digest"],
                plan_digest=plan_digest,
                test_manifest_digest=manifest_digest,
                base_sha=task.base_sha,
                model=model,
                authorized_by=operator,
                authorized_at=self._stamp(tx.now),
                expires_at=self._stamp(min(tx.now + seconds, row["expires_at"])),
            )
            identity = tx.put(document.canonical())
            return self._apply(tx, row, Event.AUTHORIZE, operator, [identity], authorization_digest=identity)

    # Writing -----------------------------------------------------------------------------------------------------

    def acquire(self, task_id: str, holder: Principal) -> Lease:
        """Take the only write lease for this task and its paths."""
        if holder.kind == "human":
            raise PolicyError("unauthorized_transition", "leases are for agents and services")
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            if State(row["state"]) not in _LEASABLE:
                raise PolicyError(ReasonCode.CONFLICT, f"a task that is {row['state']} cannot be leased")
            require_writer(tx, row, holder, self._specialists)
            paths = self._writing_step(self._load(tx, Plan, row["plan_digest"])).paths
            for other in tx.sql.execute("SELECT * FROM leases WHERE repo = ?", (row["repo"],)):
                held = other["paths"].split("\n")
                if other["task_id"] == task_id or any_overlap(paths, held):
                    raise PolicyError(
                        "lease_conflict",
                        "another writer holds this task or an overlapping path",
                        detail={"task_id": other["task_id"], "holder": other["holder"]},
                    )
            token = tx.next_token()
            expires = tx.now + self._settings.lease_seconds
            tx.sql.execute(
                "INSERT INTO leases VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, row["repo"], _holder(holder), token, "\n".join(paths), expires),
            )
            self._note(tx, row, "lease_acquired", holder, [token])
            return Lease(task_id, holder, token, self._stamp(expires))

    def renew(self, lease: Lease) -> Lease:
        with self._journal.transaction() as tx:
            self._begin(tx, lease.task_id)
            self._check_lease(tx, lease)
            expires = tx.now + self._settings.lease_seconds
            tx.sql.execute("UPDATE leases SET expires_at = ? WHERE token = ?", (expires, lease.token))
            return Lease(lease.task_id, lease.holder, lease.token, self._stamp(expires))

    def release(self, lease: Lease) -> None:
        with self._journal.transaction() as tx:
            row = self._begin(tx, lease.task_id)
            self._check_lease(tx, lease)
            if tx.sql.execute(
                "SELECT 1 FROM operations WHERE token = ? AND status = 'started'", (lease.token,)
            ).fetchone():
                raise PolicyError(ReasonCode.CONFLICT, "an operation is still running under this lease")
            tx.sql.execute("DELETE FROM leases WHERE token = ?", (lease.token,))
            self._note(tx, row, "lease_released", lease.holder, [lease.token])

    def propose(self, lease: Lease, patch: bytes, provenance: Provenance) -> TaskView:
        """Freeze a candidate patch. Each call uses up one attempt."""
        if (provenance.model is None) != (provenance.prompt_digest is None):
            # The receipts refuse this too, but only after the tests ran.
            raise PolicyError(ReasonCode.INCONSISTENT_CONTRACT, "a model and the digest of its prompt go together")
        with self._journal.transaction() as tx:
            row = self._begin(tx, lease.task_id)
            self._check_lease(tx, lease)
            patch_digest = sha256_hex(patch)
            if self._repeated(tx, row, Event.PROPOSE, lease.holder, [patch_digest, lease.token]):
                return self._view(row)
            next_state(State(row["state"]), Event.PROPOSE, lease.holder)
            require_writer(tx, row, lease.holder, self._specialists)
            allowed = self._live_authorization(tx, row).model
            # A scripted stand-in may use an invented name as long as nobody named a model.
            strict = allowed is not None or provenance.integration is Integration.INTEGRATED
            if strict and provenance.model is not None and provenance.model != allowed:
                raise PolicyError("model_not_authorized", "the operator did not name this model")
            task = self._load(tx, Task, row["task_digest"])
            plan = self._load(tx, Plan, row["plan_digest"])
            manifest = self._manifest(tx, row)
            step = self._writing_step(plan)
            paths = check_patch(patch, step.paths, tuple(p.path for p in manifest.protected))
            document = Proposal(
                candidate=CandidateBinding(
                    task_digest=row["task_digest"],
                    plan_digest=row["plan_digest"],
                    repo=task.repo,
                    base_sha=task.base_sha,
                    patch_digest=tx.put(patch),
                    test_manifest_digest=row["manifest_digest"],
                ),
                attempt=row["attempt"] + 1,
                fencing_token=lease.token,
                proposer=lease.holder,
                changed_paths=paths,
                model=provenance.model,
                prompt_digest=provenance.prompt_digest,
                exposed_to_fix=provenance.exposed_to_fix,
                integration=provenance.integration,
                proposed_at=self._stamp(tx.now),
            )
            return self._apply(
                tx, row, Event.PROPOSE, lease.holder, [patch_digest, lease.token],
                attempt=row["attempt"] + 1, proposal_digest=tx.put(document.canonical()),
                mock=self._mock(row, provenance.integration),
            )  # fmt: skip

    def revise(self, lease: Lease, reason: str) -> TaskView:
        """Withdraw the current candidate. Its test results, review and packet stop counting."""
        with self._journal.transaction() as tx:
            row = self._begin(tx, lease.task_id)
            self._check_lease(tx, lease)
            self._interrupt(tx, row, "revised")
            return self._retry_or_fail(
                tx, row, Event.REVISE, lease.holder, FailureReason(code="revised", message=reason)
            )

    def run_tests(self, lease: Lease, executor: Executor) -> TaskView:
        """Run the planned tests once for this candidate."""
        self._journal.require_sound()
        with self._journal.transaction() as tx:
            row = self._begin(tx, lease.task_id)
            self._check_lease(tx, lease)
            key = digest(["tests", row["task_digest"], row["proposal_digest"], row["attempt"]])
            if self._finished(tx, key):
                return self._view(row)
            next_state(State(row["state"]), Event.TESTS_PASSED, SERVICE)
            self._live_authorization(tx, row)
            task = self._load(tx, Task, row["task_digest"])
            plan = self._load(tx, Plan, row["plan_digest"])
            proposal = self._load(tx, Proposal, row["proposal_digest"])
            step = next((s for s in plan.steps if Capability.TEST_EXECUTE in s.capabilities), None)
            if step is None:
                raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the plan has no test step")
            deadline = min(tx.now + step.budget.wall_seconds + GRACE_SECONDS, row["expires_at"])
            request = ToolRequest(
                request_id=f"tests-{key[:32]}",
                idempotency_key=key,
                task_id=task.task_id,
                task_digest=row["task_digest"],
                plan_digest=row["plan_digest"],
                step_id=step.step_id,
                base_sha=task.base_sha,
                attempt=row["attempt"],
                fencing_token=lease.token,
                principal=lease.holder,
                tool="run-tests",
                tool_version="1",
                capability=Capability.TEST_EXECUTE,
                arguments={
                    "patch_digest": proposal.candidate.patch_digest,
                    "test_manifest_digest": row["manifest_digest"],
                },
                budget=step.budget,
                issued_at=self._stamp(tx.now),
                expires_at=self._stamp(deadline),
            )
            check_request(request, task, plan, tx.moment)
            tx.put(request.canonical())
            blobs = self._blobs(tx, proposal.candidate)
            run_id = f"{request.request_id}-{lease.token}"
            if self._gate is not None:
                # Last, so that a refusal undoes everything above and uses up nothing.
                role = self._writing_step(plan).role
                self._gate.start(task, run_id, role, digest(proposal.candidate.to_wire()), step.budget.wall_seconds)
            self._start(tx, row, key, "tests", request.request_id, deadline, lease.token)
            started = tx.now
        self._fault("tests:started")
        result = self._execute(executor, request, blobs, started)
        self._fault("tests:executed")
        stopped = self._close_run(run_id, result)
        with self._journal.transaction() as tx:
            row = self._begin(tx, lease.task_id)
            self._claim(tx, key, tx.put(result.canonical()))
            self._check_lease(tx, lease)
            manifest = self._manifest(tx, row)
            report, failure = self._judge(request, result, manifest)
            failure = failure or stopped
            receipt = self._receipt(tx, proposal, request, result, report, failure, started)
            identity = tx.put(receipt.canonical())
            mock = self._mock(row, result.integration)
            if failure is None:
                view = self._apply(
                    tx, row, Event.TESTS_PASSED, SERVICE, [identity], execution_digest=identity, mock=mock
                )
            else:
                view = self._retry_or_fail(tx, row, Event.ATTEMPT_FAILED, SERVICE, failure, [identity], mock=mock)
        self._fault("tests:committed")
        return view

    # Independent review ------------------------------------------------------------------------------------------

    def review(self, task_id: str, evaluator: Evaluator) -> TaskView:
        """Have a different identity replay the frozen candidate, once."""
        reviewer = evaluator.principal
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            key = digest(["review", row["task_digest"], row["proposal_digest"], row["attempt"]])
            if self._finished(tx, key):
                return self._view(row)
            next_state(State(row["state"]), Event.REVIEW_APPROVED, SERVICE)
            proposal = self._load(tx, Proposal, row["proposal_digest"])
            plan = self._load(tx, Plan, row["plan_digest"])
            execution = self._load(tx, ExecutionReceipt, row["execution_digest"])
            self._require_independent(reviewer, proposal.proposer)
            seconds = max(step.budget.wall_seconds for step in plan.steps)
            deadline = min(tx.now + seconds + GRACE_SECONDS, row["expires_at"])
            blobs = self._blobs(tx, proposal.candidate)
            self._start(tx, row, key, "review", f"review-{key[:32]}", deadline, None)
        self._fault("review:started")
        replay: ExecutionReceipt | None = None
        review: ReviewReceipt | None = None
        failure: FailureReason | None = None
        try:
            replay, review = evaluator.replay(proposal.candidate, blobs, execution)
        except GefiModelError as error:
            failure = _failure(error)
        except Exception as error:  # noqa: BLE001 - an evaluator fault must become a recorded failure
            failure = FailureReason(code="evaluator_error", message=type(error).__name__)
        self._fault("review:executed")
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            stored = [tx.put(d.canonical()) for d in (review, replay) if d is not None]
            self._claim(tx, key, stored[0] if stored else None)
            mock = self._mock(row, evaluator.integration)
            if review is not None and failure is None:
                mock = self._mock(row, review.integration) or mock
                try:
                    failure = self._judge_review(tx, review, replay, reviewer, execution, proposal, row)
                except GefiModelError as error:
                    failure = _failure(error)
            if failure is None:
                view = self._apply(tx, row, Event.REVIEW_APPROVED, SERVICE, stored, review_digest=stored[0], mock=mock)
            else:
                view = self._retry_or_fail(tx, row, Event.ATTEMPT_FAILED, SERVICE, failure, stored, mock=mock)
        self._fault("review:committed")
        return view

    def hand_off(self, task_id: str) -> TaskView:
        """Assemble the packet for a person and release the writer's lease."""
        with self._journal.transaction() as tx:
            row = self._row(tx, task_id)
            runs = [self._load(tx, ExecutionReceipt, d) for d in self._runs(tx, row)]
        # Asked outside the transaction, so that a slow runner holds up nobody.
        answers = [(ask(self._independence, run), run) for run in runs]
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            if self._repeated(tx, row, Event.HAND_OFF, SERVICE, [row["review_digest"]]):
                return self._view(row)
            next_state(State(row["state"]), Event.HAND_OFF, SERVICE)
            require_settled(tx, row)
            require_clear(tx, row, self._specialists)
            review = self._load(tx, ReviewReceipt, row["review_digest"])
            if tx.moment >= parse_timestamp(review.expires_at):
                raise PolicyError(ReasonCode.EXPIRED, "the review has expired; revise and review again")
            proposal = self._load(tx, Proposal, row["proposal_digest"])
            execution = self._load(tx, ExecutionReceipt, row["execution_digest"])
            replay = self._load(tx, ExecutionReceipt, review.replay_receipt_digest or "")
            authorization = self._live_authorization(tx, row)
            if runs != [execution, replay]:
                raise PolicyError(ReasonCode.CONFLICT, "the candidate changed in the meantime")
            if said := [tx.put(answer.canonical()) for answer, _ in answers if answer is not None]:
                self._note(tx, row, "independence", SERVICE, said)
            packet = ReviewPacket(
                task=self._load(tx, Task, row["task_digest"]),
                plan=self._load(tx, Plan, row["plan_digest"]),
                test_manifest=self._manifest(tx, row),
                authorization=authorization,
                proposal=proposal,
                execution=execution,
                replay=replay,
                review=review,
                failed_attempts=self._failures(tx, task_id),
                integration=Integration.MOCK if row["mock"] else Integration.INTEGRATED,
                qualification_blockers=(
                    *self._blockers(row, proposal, (execution, replay)),
                    *objections(answers, proposal.changed_paths, tx.moment),
                ),
                created_at=self._stamp(tx.now),
                expires_at=min(review.expires_at, authorization.expires_at, self._stamp(row["expires_at"])),
            )
            tx.sql.execute("DELETE FROM leases WHERE task_id = ?", (task_id,))
            return self._apply(
                tx, row, Event.HAND_OFF, SERVICE, [row["review_digest"]], packet_digest=tx.put(packet.canonical())
            )

    def _runs(self, tx: Transaction, row: sqlite3.Row) -> tuple[str, ...]:
        """The writer's run and its replay, once there is a review."""
        if row["execution_digest"] is None or row["review_digest"] is None:
            return ()
        replay = self._load(tx, ReviewReceipt, row["review_digest"]).replay_receipt_digest
        return (row["execution_digest"], replay or "")

    def decide(
        self, task_id: str, operator: Principal, *, packet_digest: str, base_sha: str, accept: bool, reason: str
    ) -> TaskView:
        """Record a local decision. Published acceptance requires the publication desk's fresh feedback."""
        return self._decide(
            task_id,
            operator,
            packet_digest=packet_digest,
            base_sha=base_sha,
            accept=accept,
            reason=reason,
        )

    def _decide(
        self,
        task_id: str,
        operator: Principal,
        *,
        packet_digest: str,
        base_sha: str,
        accept: bool,
        reason: str,
        publication_feedback: tuple[str, str] | None = None,
    ) -> TaskView:
        self._require_operator(operator)
        if accept:
            self._journal.require_sound()
        event = Event.ACCEPT if accept else Event.REJECT
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            if self._repeated(tx, row, event, operator, [packet_digest]):
                return self._view(row)
            next_state(State(row["state"]), event, operator)
            if packet_digest != row["packet_digest"]:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the packet changed since it was read")
            packet = self._load(tx, ReviewPacket, packet_digest)
            candidate = packet.proposal.candidate
            self._require_independent(operator, packet.proposal.proposer)
            self._require_independent(operator, packet.review.reviewer)
            if accept:
                self._live_authorization(tx, row)
                if tx.moment >= parse_timestamp(packet.expires_at):
                    raise PolicyError(ReasonCode.EXPIRED, "the review packet has expired")
                if base_sha != candidate.base_sha:
                    raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the base commit has moved")
                tx.get(candidate.patch_digest)
                check_review(packet.review, packet.execution, candidate, tx.moment)
                self._check_publication_acceptance(tx, row, packet_digest, operator, publication_feedback)
            decision = Decision(
                task_id=task_id,
                packet_digest=packet_digest,
                candidate=candidate,
                decided_by=operator,
                verdict="accepted" if accept else "rejected",
                reason=reason,
                integration=Integration.MOCK if row["mock"] else packet.integration,
                decided_at=self._stamp(tx.now),
            )
            return self._apply(tx, row, event, operator, [packet_digest], decision_digest=tx.put(decision.canonical()))

    def _check_publication_acceptance(
        self,
        tx: Transaction,
        row: sqlite3.Row,
        packet_digest: str,
        operator: Principal,
        observation: tuple[str, str] | None,
    ) -> None:
        task_id = row["task_id"]
        if (
            tx.sql.execute(
                "SELECT 1 FROM effects WHERE task_id = ? AND kind IN ('branch', 'commit', 'pull', 'notice') LIMIT 1",
                (task_id,),
            ).fetchone()
            is None
        ):
            return
        if observation is None:
            raise PolicyError(
                "publication_feedback_required", "accept this published packet through the publication desk"
            )
        feedback, request = observation
        latest = tx.sql.execute(
            "SELECT json_extract(body, '$.refs[0]'), json_extract(body, '$.refs[1]')"
            " FROM events WHERE task_id = ? AND json_extract(body, '$.event') = 'feedback_read'"
            " ORDER BY sequence DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        if latest is None or tuple(latest) != (feedback, packet_digest):
            raise PolicyError("feedback_changed", "newer feedback arrived before the decision")
        proof = self._load(tx, Feedback, feedback)
        if proof.observation_digest is None or proof.outcome != "person_decides" or not proof.independent_approvals:
            raise PolicyError(
                "publication_review_incomplete", "required checks and independent approval must be current"
            )
        self._note(tx, row, "publication_acceptance", operator, [packet_digest, proof.head_sha, feedback, request])

    # Stopping and recovering -------------------------------------------------------------------------------------

    def cancel(self, task_id: str, actor: Principal, reason: str, executor: Executor | None = None) -> TaskView:
        """Stop a task. An agent may cancel only while it holds the lease; a person must be an operator."""
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            if self._repeated(tx, row, Event.CANCEL, actor, [reason]):
                return self._view(row)
            if actor.kind == "human":
                self._require_operator(actor)
            elif actor != SERVICE:
                held = tx.sql.execute("SELECT holder FROM leases WHERE task_id = ?", (task_id,)).fetchone()
                if held is None or held["holder"] != _holder(actor):
                    raise PolicyError("unauthorized_transition", "only the lease holder may cancel")
            running = self._interrupt(tx, row, "cancelled")
            failure = FailureReason(code=ReasonCode.CANCELLED, message=reason)
            view = self._stop(tx, row, Event.CANCEL, actor, failure, [reason])
        if executor is not None:
            for request_id in running:
                executor.cancel(request_id)
        return view

    def observe(self, task_id: str, *, base_sha: str, snapshot: Contract | None = None) -> TaskView:
        """Compare the task with the source as it is now. Any change ends the task and voids its approvals."""
        with self._journal.transaction() as tx:
            row = self._begin(tx, task_id)
            task = self._load(tx, Task, row["task_digest"])
            changed = None
            if base_sha != task.base_sha:
                changed = FailureReason(code="base_changed", message="The base commit is no longer the pinned one")
            elif snapshot is not None and snapshot.digest() != row["snapshot_digest"]:
                changed = FailureReason(code="source_changed", message="The issue or pull request changed")
            if changed is None:
                return self._view(row)
            self._interrupt(tx, row, "superseded")
            return self._stop(tx, row, Event.SUPERSEDE, SERVICE, changed, [base_sha])

    def recover(self) -> tuple[TaskView, ...]:
        """Apply every expiry. Call this at start-up; each other method also does it first."""
        with self._journal.transaction() as tx:
            before = {r["task_id"]: r["state"] for r in tx.sql.execute("SELECT task_id, state FROM tasks")}
            self._sweep(tx)
            rows = tx.sql.execute("SELECT * FROM tasks ORDER BY task_id").fetchall()
            return tuple(self._view(row) for row in rows if row["state"] != before[row["task_id"]])

    def void(self, operator: Principal, reason: str) -> None:
        """After a restored backup: every grant, lease and authorization that was given until now stops counting."""
        self._require_operator(operator)
        self._journal.void(operator.to_wire(), reason[:500])

    # Internals: rows and events ----------------------------------------------------------------------------------

    @staticmethod
    def _stamp(seconds: int) -> str:
        return format_timestamp(datetime.fromtimestamp(seconds, UTC))

    @staticmethod
    def _view(row: sqlite3.Row) -> TaskView:
        return TaskView(
            task_id=row["task_id"],
            state=State(row["state"]),
            attempt=row["attempt"],
            integration=Integration.MOCK if row["mock"] else Integration.INTEGRATED,
            plan_digest=row["plan_digest"],
            manifest_digest=row["manifest_digest"],
            packet_digest=row["packet_digest"],
            failure_code=row["failure_code"],
        )

    @staticmethod
    def _row(tx: Transaction, task_id: str) -> sqlite3.Row:
        row: sqlite3.Row | None = tx.sql.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise GefiModelError(ReasonCode.NOT_FOUND, "no such task", detail={"task_id": task_id})
        return row

    def _begin(self, tx: Transaction, task_id: str) -> sqlite3.Row:
        self._sweep(tx)
        return self._row(tx, task_id)

    def _load[C: Contract](self, tx: Transaction, kind: type[C], identity: str) -> C:
        document = self._registry.parse(tx.get(identity))
        if not isinstance(document, kind):
            raise GefiModelError("journal_corrupt", "a stored document has the wrong type")
        return document

    @staticmethod
    def _manifest(tx: Transaction, row: sqlite3.Row) -> TestManifest:
        return TestManifest.model_validate_json(tx.get(row["manifest_digest"]))

    @staticmethod
    def _blobs(tx: Transaction, candidate: CandidateBinding) -> Blobs:
        return {d: tx.get(d) for d in (candidate.patch_digest, candidate.test_manifest_digest)}

    @staticmethod
    def _mock(row: sqlite3.Row, integration: Integration) -> int:
        """Once a mock has taken part, the task stays a mock."""
        return int(bool(row["mock"]) or integration is not Integration.INTEGRATED)

    @staticmethod
    def _event_key(task_id: str, event: str, actor: Principal, refs: list[Any]) -> str:
        return digest([task_id, event, actor.to_wire(), refs])

    def _repeated(self, tx: Transaction, row: sqlite3.Row, event: Event, actor: Principal, refs: list[Any]) -> bool:
        """True if this exact transition is the last thing that happened: a duplicate delivery, so do nothing."""
        last = tx.sql.execute(
            "SELECT json_extract(body, '$.idempotency_key') FROM events WHERE task_id = ?"
            " ORDER BY sequence DESC LIMIT 1",
            (row["task_id"],),
        ).fetchone()
        return bool(last and last[0] == self._event_key(row["task_id"], event, actor, refs))

    def _record(
        self,
        tx: Transaction,
        task_id: str,
        event: str,
        source: str | None,
        target: str,
        attempt: int,
        actor: Principal,
        refs: list[Any],
        failure: FailureReason | None = None,
    ) -> None:
        tx.append(
            task_id,
            {
                "event": str(event),
                "from": None if source is None else str(source),
                "to": str(target),
                "attempt": attempt,
                "actor": actor.to_wire(),
                "refs": refs,
                "failure": failure.to_wire() if failure else None,
                "idempotency_key": self._event_key(task_id, event, actor, refs),
            },
        )

    def _note(self, tx: Transaction, row: sqlite3.Row, event: str, actor: Principal, refs: list[Any]) -> None:
        self._record(tx, row["task_id"], event, row["state"], row["state"], row["attempt"], actor, refs)

    def _apply(
        self,
        tx: Transaction,
        row: sqlite3.Row,
        event: Event,
        actor: Principal,
        refs: list[Any],
        failure: FailureReason | None = None,
        **columns: Any,
    ) -> TaskView:
        """The only place where a task changes state."""
        target = next_state(State(row["state"]), event, actor)
        values = {**columns, "state": str(target)}
        assignments = ", ".join(f"{name} = :{name}" for name in values)
        tx.sql.execute(
            f"UPDATE tasks SET {assignments} WHERE task_id = :id",  # noqa: S608 - names are literals in this file
            {**values, "id": row["task_id"]},
        )
        if "proposal_digest" in columns:
            drop_questions(tx, row["task_id"])
        attempt = columns.get("attempt", row["attempt"])
        self._record(tx, row["task_id"], event, row["state"], target, attempt, actor, refs, failure)
        self._fault(f"before-commit:{event}")
        return self._view(self._row(tx, row["task_id"]))

    def _stop(
        self, tx: Transaction, row: sqlite3.Row, event: Event, actor: Principal, why: FailureReason,
        refs: list[Any], **columns: Any,
    ) -> TaskView:  # fmt: skip
        tx.sql.execute("DELETE FROM leases WHERE task_id = ?", (row["task_id"],))
        return self._apply(tx, row, event, actor, refs, why, failure_code=why.code, **columns)

    def _retry_or_fail(
        self, tx: Transaction, row: sqlite3.Row, event: Event, actor: Principal, why: FailureReason,
        refs: list[Any] | None = None, **columns: Any,
    ) -> TaskView:  # fmt: skip
        """Drop the candidate. Go back for another attempt, or fail once they are used up."""
        columns |= dict.fromkeys(_CANDIDATE_COLUMNS)
        view = self._apply(tx, row, event, actor, refs or [], why, **columns)
        task = self._load(tx, Task, row["task_digest"])
        step = self._writing_step(self._load(tx, Plan, row["plan_digest"]))
        if view.attempt < min(task.budget.max_attempts, step.budget.max_attempts):
            return view
        return self._stop(tx, self._row(tx, row["task_id"]), Event.FAIL, SERVICE, why, [view.attempt])

    # Internals: authority ----------------------------------------------------------------------------------------

    def _require_operator(self, principal: Principal) -> None:
        if principal.kind != "human" or principal.id not in self._operators:
            raise PolicyError("unauthorized_transition", "only a configured operator may do this")

    @staticmethod
    def _require_independent(actor: Principal, other: Principal) -> None:
        if actor.id.casefold() == other.id.casefold():
            raise PolicyError(ReasonCode.SELF_REVIEW, "this step needs a different identity")

    @staticmethod
    def _check_lease(tx: Transaction, lease: Lease) -> None:
        held = tx.sql.execute("SELECT * FROM leases WHERE task_id = ?", (lease.task_id,)).fetchone()
        if held is None or held["token"] != lease.token or held["holder"] != _holder(lease.holder):
            raise PolicyError("stale_lease", "the lease has expired or was replaced")

    def _live_authorization(self, tx: Transaction, row: sqlite3.Row) -> Authorization:
        document = self._load(tx, Authorization, row["authorization_digest"])
        if (document.plan_digest, document.test_manifest_digest) != (row["plan_digest"], row["manifest_digest"]):
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the authorization covers another plan")
        if tx.moment >= parse_timestamp(document.expires_at):
            raise PolicyError(ReasonCode.EXPIRED, "the authorization has expired")
        if parse_timestamp(document.authorized_at).timestamp() <= tx.epoch:
            raise PolicyError(
                "authority_voided", "the authorization is from before the journal was restored or upgraded"
            )
        return document

    @staticmethod
    def _writing_step(plan: Plan) -> PlanStep:
        for step in plan.steps:
            if Capability.PATCH_PROPOSE in step.capabilities:
                return step
        raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the plan is read-only")

    @staticmethod
    def _model_tokens(tx: Transaction, row: sqlite3.Row) -> int:
        """Tokens reserved so far under this plan, by a writer and by every question to a specialist."""
        return int(
            tx.sql.execute(
                "SELECT coalesce(sum(json_extract(body, '$.refs[2]')), 0) FROM events"
                " WHERE task_id = ? AND json_extract(body, '$.event') = 'model_asked'"
                " AND json_extract(body, '$.refs[0]') = ?",
                (row["task_id"], row["plan_digest"]),
            ).fetchone()[0]
        )

    # Internals: operations ---------------------------------------------------------------------------------------

    @staticmethod
    def _finished(tx: Transaction, key: str) -> bool:
        """False if the operation is new, True if it already finished. Refuses to run it a second time."""
        row = tx.sql.execute("SELECT status FROM operations WHERE key = ?", (key,)).fetchone()
        if row is None:
            return False
        if row["status"] == "finished":
            return True
        raise PolicyError("operation_in_doubt", f"this operation is already {row['status']}")

    @staticmethod
    def _start(
        tx: Transaction, row: sqlite3.Row, key: str, kind: str, request_id: str, deadline: int, token: int | None
    ) -> None:
        tx.sql.execute(
            "INSERT INTO operations VALUES (?, ?, ?, ?, ?, ?, 'started', ?, NULL)",
            (key, row["task_id"], kind, row["attempt"], token, request_id, deadline),
        )

    @staticmethod
    def _claim(tx: Transaction, key: str, result: str | None) -> None:
        """Accept a result only while its operation is still wanted."""
        done = tx.sql.execute(
            "UPDATE operations SET status = 'finished', result_digest = ? WHERE key = ? AND status = 'started'",
            (result, key),
        )
        if done.rowcount != 1:
            raise PolicyError("late_result", "the operation was cancelled or interrupted; its result is discarded")

    @staticmethod
    def _interrupt(tx: Transaction, row: sqlite3.Row, status: str) -> list[str]:
        """End running operations of a task and return the request IDs an executor may still be working on."""
        running = [
            r["request_id"]
            for r in tx.sql.execute(
                "SELECT request_id FROM operations WHERE task_id = ? AND status = 'started' AND kind = 'tests'",
                (row["task_id"],),
            )
        ]
        tx.sql.execute(
            "UPDATE operations SET status = ? WHERE task_id = ? AND status = 'started'", (status, row["task_id"])
        )
        return running

    def _sweep(self, tx: Transaction) -> None:
        marks = ", ".join("?" * len(ACTIVE))
        expired = tx.sql.execute(
            f"SELECT * FROM tasks WHERE expires_at <= ? AND state IN ({marks})",  # noqa: S608 - placeholders only
            (tx.now, *sorted(ACTIVE)),
        ).fetchall()
        for row in expired:
            self._interrupt(tx, row, "interrupted")
            why = FailureReason(code=ReasonCode.TIMED_OUT, message="The task passed its deadline")
            self._stop(tx, row, Event.TIME_OUT, SERVICE, why, [])
        for lease in tx.sql.execute("SELECT * FROM leases WHERE expires_at <= ?", (tx.now,)).fetchall():
            tx.sql.execute("DELETE FROM leases WHERE token = ?", (lease["token"],))
            self._note(tx, self._row(tx, lease["task_id"]), "lease_expired", SERVICE, [lease["token"]])
        orphans = tx.sql.execute(
            "SELECT task_id FROM operations WHERE status = 'started' AND"
            " (deadline <= ? OR (token IS NOT NULL AND token NOT IN (SELECT token FROM leases)))",
            (tx.now,),
        ).fetchall()
        for orphan in orphans:
            row = self._row(tx, orphan["task_id"])
            self._interrupt(tx, row, "interrupted")
            why = FailureReason(
                code="interrupted", message="An operation stopped without a result and was not run again"
            )
            self._retry_or_fail(tx, row, Event.ATTEMPT_FAILED, SERVICE, why)

    def _close_run(self, run_id: str, result: ToolResult) -> FailureReason | None:
        """Settle the run with the gate. A run that was halted or declared lost meanwhile does not count."""
        if self._gate is None:
            return None
        outcome: Any = result.status if result.status in ("succeeded", "timed_out") else "failed"
        try:
            self._gate.finish(run_id, outcome, result.usage.wall_ms)
        except GefiModelError as error:
            return _failure(error)
        except Exception as error:  # noqa: BLE001 - an unsettled run must not count as a good one
            return FailureReason(code="run_gate_error", message=type(error).__name__)
        return None

    def _execute(self, executor: Executor, request: ToolRequest, blobs: Blobs, started: int) -> ToolResult:
        """Run the executor. Any fault becomes a failed result, because the command may already have run."""
        try:
            result = executor.execute(request, blobs)
            check_result(result, request)
            if result.integration is not executor.integration:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "executor and result disagree about being a mock")
            return result
        except GefiModelError as error:
            failure = _failure(error)
        except Exception as error:  # noqa: BLE001 - see docstring
            failure = FailureReason(code="executor_error", message=type(error).__name__)
        return ToolResult(
            request_id=request.request_id,
            request_digest=request.digest(),
            status="unavailable" if failure.code == ReasonCode.UNAVAILABLE else "failed",
            failure=failure,
            usage=ResourceUsage(),
            integration=executor.integration,
            started_at=self._stamp(started),
            finished_at=self._stamp(started),
        )

    @staticmethod
    def _judge(
        request: ToolRequest, result: ToolResult, manifest: TestManifest
    ) -> tuple[TestReport | None, FailureReason | None]:
        """Decide from the individual tests. A tool saying `succeeded` is not enough."""
        report = None
        if result.output:
            try:
                report = TestReport.model_validate_json(canonical_bytes(result.output))
            except (GefiModelError, ValidationError):
                return None, FailureReason(code="invalid_report", message="The test report is malformed")
        if result.failure is not None:
            return report, result.failure
        if report is None:
            return None, FailureReason(code="invalid_report", message="The tool returned no test report")
        return report, Controller._missing(report.tests, manifest)

    @staticmethod
    def _missing(tests: tuple[Any, ...], manifest: TestManifest) -> FailureReason | None:
        outcomes = {t.test_id: t.outcome for t in tests}
        if len(outcomes) != len(tests):
            return FailureReason(code="invalid_report", message="A test is reported twice")
        absent = [t for t in manifest.test_ids if outcomes.get(t) in (None, "not_run", "skipped")]
        if absent:
            return FailureReason(code="tests_not_run", message=f"{len(absent)} required tests have no result")
        if "failed" in outcomes.values() or "not_run" in outcomes.values():
            return FailureReason(code="tests_failed", message="At least one test did not pass")
        return None

    def _receipt(
        self,
        tx: Transaction,
        proposal: Proposal,
        request: ToolRequest,
        result: ToolResult,
        report: TestReport | None,
        failure: FailureReason | None,
        started: int,
    ) -> ExecutionReceipt:
        statuses = {"succeeded": "failed"}  # A tool that succeeded but proved too little has still failed.
        status: Any = "passed" if failure is None else statuses.get(result.status, result.status)
        if status == "unavailable":
            evidence = EvidenceClass.UNAVAILABLE
        elif failure is not None:
            evidence = EvidenceClass.FAILED
        elif result.integration is Integration.MOCK:
            evidence = EvidenceClass.SYNTHETIC_BENCHMARK
        else:
            evidence = EvidenceClass.REPRODUCED
        return ExecutionReceipt(
            receipt_id=f"exec-{request.idempotency_key[:32]}",
            candidate=proposal.candidate,
            purpose="candidate",
            request_digest=request.digest(),
            result_digest=result.digest(),
            actor=proposal.proposer,
            attempt=request.attempt,
            fencing_token=request.fencing_token,
            toolchain=report.toolchain if report else (ToolchainEntry(name="not-reported", version="unknown"),),
            model=proposal.model,
            prompt_digest=proposal.prompt_digest,
            exposed_to_fix=proposal.exposed_to_fix,
            isolation=report.isolation
            if report
            else Isolation(profile="not-reported", network="unknown", enforced=False),
            status=status,
            failure=failure,
            tests=report.tests if report and len({t.test_id for t in report.tests}) == len(report.tests) else (),
            usage=result.usage,
            evidence_class=evidence,
            integration=result.integration,
            started_at=self._stamp(started),
            finished_at=self._stamp(tx.now),
        )

    def _judge_review(
        self,
        tx: Transaction,
        review: ReviewReceipt,
        replay: ExecutionReceipt | None,
        reviewer: Principal,
        execution: ExecutionReceipt,
        proposal: Proposal,
        row: sqlite3.Row,
    ) -> FailureReason | None:
        check_review(review, execution, proposal.candidate, tx.moment)
        if review.reviewer != reviewer or review.kind != "independent_replay":
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the review is not this evaluator's replay")
        if review.verdict != "approved":
            return review.reasons[0]
        if (
            replay is None
            or replay.digest() != review.replay_receipt_digest
            or replay.candidate != proposal.candidate
            or replay.purpose != "replay"
            or replay.actor != reviewer
            or replay.status != "passed"
            or replay.integration is not review.integration
        ):
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the replay does not support the review")
        return self._missing(replay.tests, self._manifest(tx, row))

    def _failures(self, tx: Transaction, task_id: str) -> tuple[FailureReason, ...]:
        rows = tx.sql.execute(
            "SELECT json_extract(body, '$.failure') FROM events WHERE task_id = ?"
            " AND json_extract(body, '$.event') IN ('attempt_failed', 'revise') ORDER BY sequence",
            (task_id,),
        )
        return tuple(FailureReason.model_validate_json(row[0]) for row in rows)

    @staticmethod
    def _blockers(
        row: sqlite3.Row, proposal: Proposal, receipts: tuple[ExecutionReceipt, ...]
    ) -> tuple[FailureReason, ...]:
        """What still stands between this packet and a qualified result."""
        found = {"identity_not_authenticated": "Principals are claimed names; nothing here authenticates them"}
        if row["mock"]:
            found["mock_component"] = "At least one component that took part was a mock"
        if proposal.model is None:
            found["no_model"] = "No model produced this patch"
        if proposal.exposed_to_fix:
            found["exposed_to_fix"] = "The proposer could have seen the reference fix"
        if not all(r.isolation.enforced and r.isolation.network == "denied" for r in receipts):
            found["isolation_not_enforced"] = "Tests ran without verified isolation"
        return tuple(FailureReason(code=code, message=message) for code, message in found.items())
