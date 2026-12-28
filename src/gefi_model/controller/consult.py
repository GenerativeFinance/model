"""Questions to a specialist runtime, inside one authorized plan step.

An operator permits named specialists, askers and a number of calls. A question is a document without a time, so asking
it again finds the first one. The runtime names the specialist for it; when it cannot, an operator does.

Each call is recorded before it starts, and reserves the most that the specialist may use. After a crash the call counts
as used. Its late answer is refused by the fencing token, and once its time is over the next `run` makes a new counted
call. So there is at most one accepted answer, and none that was paid for in secret.

    ready -> started -> done            an answer, a proposal or a registered calculation
                     -> needs_person    no specialist, no model, a refusal or a fault: an operator chooses or closes
    done  -> escalated -> done, closed  a reviewer disputes the answer and an operator decides
    any open state -> closed            an operator halts it; a call that runs is told to stop
                                        and so does a new proposal, except for a disputed answer

No packet goes to a person while a question is open. An answer approves nothing.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from gefi_model.canonical import digest, sha256_hex, strict_loads
from gefi_model.contracts import (
    Capability,
    DataClass,
    Plan,
    PlanStep,
    Principal,
    Task,
    parse_timestamp,
)
from gefi_model.controller.documents import (
    ConsultationPermit,
    Proposal,
    QuestionSource,
    SpecialistQuestion,
    SpecialistRef,
    SpecialistReply,
)
from gefi_model.controller.engine import (
    GRACE_SECONDS,
    MAX_APPROVAL_SECONDS,
    SERVICE,
    Controller,
    Lease,
    Provenance,
    TaskView,
)
from gefi_model.controller.journal import Transaction
from gefi_model.controller.peers import PROPOSE_PATCH
from gefi_model.controller.states import State
from gefi_model.controller.team import serving
from gefi_model.controller.writer import patch_from
from gefi_model.errors import ContractError, GefiModelError, PolicyError, ReasonCode
from gefi_model.paths import outside_scope
from gefi_model.ports import Specialist, SpecialistAnswer, SpecialistRequest, Specialists, SpecialistSource

KIND = "consultation"
_PATCH = PROPOSE_PATCH["name"]
OPEN = ("ready", "started", "needs_person", "escalated")
_STATES = frozenset({State.AUTHORIZED, State.PROPOSED, State.TESTED, State.REVIEWED})
_SENSITIVITY = {DataClass.PUBLIC: 0, DataClass.SYNTHETIC: 0, DataClass.INTERNAL: 1, DataClass.RESTRICTED: 2}
_ANSWERS = frozenset({"completed", "proposed", "calculation"})


@dataclass(frozen=True)
class Consultation:
    """Where one question stands. `specialist_id` is who it is for, `reply` the last answer that was accepted."""

    question_digest: str
    status: str
    calls: int
    specialist_id: str | None
    why: str
    candidates: tuple[str, ...]
    reply: SpecialistReply | None


@dataclass(frozen=True)
class _Call:
    question: SpecialistQuestion
    request: SpecialistRequest
    offer: Specialist
    task: Task
    role: str
    number: int
    token: int


class ConsultationDesk:
    def __init__(self, controller: Controller, specialists: Specialists) -> None:
        self._c, self._runtime = controller, specialists

    # An operator permits -----------------------------------------------------------------------------------------

    def permit(
        self,
        task_id: str,
        operator: Principal,
        *,
        plan_digest: str,
        step_id: str,
        specialists: tuple[tuple[str, str], ...],
        askers: tuple[Principal, ...],
        max_calls: int,
        tools: tuple[str, ...] = (),
        seconds: int = 3600,
    ) -> str:
        c = self._c
        c._require_operator(operator)
        if not 0 < seconds <= MAX_APPROVAL_SECONDS:
            raise PolicyError(ReasonCode.INVALID_FIELD, "a permit lasts at most one day")
        if any(asker.kind == "human" for asker in askers):
            raise PolicyError("unauthorized_transition", "a permit is for agents and services")
        with c._journal.transaction() as tx:
            row = self._live(tx, task_id)
            if plan_digest != row["plan_digest"]:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the plan changed since it was shown")
            _step(c._load(tx, Plan, plan_digest), step_id)
            try:
                document = ConsultationPermit(
                    task_id=task_id,
                    plan_digest=plan_digest,
                    step_id=step_id,
                    specialists=tuple(SpecialistRef(specialist_id=n, version=v) for n, v in specialists),
                    askers=askers,
                    tools=tools,
                    max_calls=max_calls,
                    permitted_by=operator,
                    permitted_at=c._stamp(tx.now),
                    expires_at=c._stamp(min(tx.now + seconds, row["expires_at"])),
                )
            except ValidationError as error:
                raise PolicyError(ReasonCode.INVALID_FIELD, error.errors(include_input=False)[0]["msg"]) from None
            identity = tx.put(document.canonical())
            tx.sql.execute(
                "INSERT OR IGNORE INTO permits (digest, task_id, kind) VALUES (?, ?, ?)", (identity, task_id, KIND)
            )
            c._note(tx, row, "consultation_permitted", operator, [identity])
            return identity

    def withdraw(self, permit_digest: str, operator: Principal) -> None:
        """Stops every question under the permit, also one that runs now."""
        c = self._c
        c._require_operator(operator)
        with c._journal.transaction() as tx:
            permit = self._permit(tx, permit_digest, withdrawn=True)
            tx.sql.execute("UPDATE permits SET withdrawn = 1 WHERE digest = ?", (permit_digest,))
            c._note(tx, c._row(tx, permit.task_id), "permit_withdrawn", operator, [permit_digest])

    # An agent asks -----------------------------------------------------------------------------------------------

    def ask(
        self,
        permit_digest: str,
        asker: Principal,
        text: str,
        *,
        paths: tuple[str, ...] = (),
        sources: tuple[SpecialistSource, ...] = (),
        figure: bool = False,
    ) -> Consultation:
        """Record a question and who answers it. Nothing runs yet. The same question again returns where it stands."""
        c = self._c
        with c._journal.transaction() as tx:
            permit = self._permit(tx, permit_digest)
            row = self._live(tx, permit.task_id)
            self._may_ask(tx, row, permit, asker)
            task = c._load(tx, Task, row["task_digest"])
            step = _step(c._load(tx, Plan, permit.plan_digest), permit.step_id)
            if bad := outside_scope(paths, step.paths or task.allowed_paths):
                raise PolicyError(ReasonCode.PATH_OUT_OF_SCOPE, "a file is outside the step", detail={"paths": bad})
            over = [
                s.source_id for s in sources if _SENSITIVITY[DataClass(s.data_class)] > _SENSITIVITY[task.data_class]
            ]
            if over:
                raise PolicyError("data_class_denied", "a source is more sensitive than the task", detail={"ids": over})
            if len({s.source_id for s in sources}) != len(sources):
                raise PolicyError(ReasonCode.INVALID_FIELD, "two sources have one name")
            question = SpecialistQuestion(
                task_id=task.task_id,
                task_digest=row["task_digest"],
                permit_digest=permit_digest,
                asked_by=asker,
                about_proposal=row["proposal_digest"],
                text=text,
                paths=paths,
                sources=tuple(
                    QuestionSource(
                        source_id=s.source_id,
                        kind=s.kind,
                        sha256=tx.put(s.text.encode("utf-8")),
                        data_class=DataClass(s.data_class),
                        as_of=s.as_of,
                        optional=s.optional,
                    )
                    for s in sorted(sources, key=lambda s: s.source_id)
                ),
                figure=figure,
            )
            key = tx.put(question.canonical())
            if self._effect(tx, key) is not None:
                return self._view(tx, key)
            permitted = frozenset((s.specialist_id, s.version) for s in permit.specialists)
        # Outside the transaction: a router may be a model. It decides nothing but the name.
        found = self._runtime.assign(text, paths, permitted)
        known = {name for name, _ in permitted}
        chosen = found.specialist_id if found.state == "assigned" and found.specialist_id in known else None
        why = found.why if chosen or found.state != "assigned" else "specialist_not_permitted"
        with c._journal.transaction() as tx:
            row = self._live(tx, permit.task_id)
            if self._effect(tx, key) is None:
                tx.sql.execute(
                    "INSERT INTO effects VALUES (?, ?, ?, ?, ?, ?, 0, 0, NULL)",
                    (key, permit.task_id, KIND, row["attempt"], tx.next_token(), "ready" if chosen else "needs_person"),
                )
                names = [name for name in found.candidates if name in known]
                c._note(tx, row, "question_assigned", SERVICE, [key, chosen, why[:200], names, found.digest])
            return self._view(tx, key)

    def choose(self, question_digest: str, operator: Principal, specialist_id: str) -> Consultation:
        """An operator names the specialist, or lets the same one try again."""
        c = self._c
        c._require_operator(operator)
        with c._journal.transaction() as tx:
            _, permit, row, effect = self._open(tx, question_digest)
            if effect["status"] != "needs_person":
                raise PolicyError(ReasonCode.CONFLICT, f"a question that is {effect['status']} needs no choice")
            if specialist_id not in {s.specialist_id for s in permit.specialists}:
                raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the permit does not name this specialist")
            self._set(tx, question_digest, "ready")
            c._note(tx, row, "question_assigned", operator, [question_digest, specialist_id, "operator", [], None])
            return self._view(tx, question_digest)

    # The service runs it -----------------------------------------------------------------------------------------

    def run(self, question_digest: str) -> Consultation:
        """Get the answer. Safe to repeat: a finished question is not asked again, and a running one is not doubled."""
        c = self._c
        c._journal.require_sound()
        with c._journal.transaction() as tx:
            if self._status(tx, question_digest) in ("done", "escalated", "closed"):
                return self._view(tx, question_digest)
            call = self._start(tx, question_digest)
        c._fault("consultation:started")
        started = time.monotonic()
        answer: SpecialistAnswer | None = None
        problem: str | None = None
        try:
            answer = self._runtime.ask(call.request, _seldom(self._wanted(call, question_digest)))
            problem = self._mismatch(answer, call)
        except GefiModelError as error:
            problem = error.code
        except Exception as error:  # noqa: BLE001 - a fault of the runtime must become a recorded one
            problem = f"runtime_error:{type(error).__name__}"
        c._fault("consultation:answered")
        if c._gate is not None:
            good = problem is None and answer is not None and answer.state != "cancelled"
            outcome: Literal["succeeded", "failed"] = "succeeded" if good else "failed"
            try:
                c._gate.finish(_run_id(call), outcome, round((time.monotonic() - started) * 1000))
            except GefiModelError as error:
                problem = error.code
        with c._journal.transaction() as tx:
            view = self._accept(tx, question_digest, call, answer, problem)
        c._fault("consultation:recorded")
        return view

    # People and reviewers ----------------------------------------------------------------------------------------

    def escalate(self, question_digest: str, reviewer: Principal, reason: str) -> Consultation:
        """A reviewer of the task disputes an answer. Whoever asked cannot, and neither can the runtime."""
        c = self._c
        with c._journal.transaction() as tx:
            question, _, row, effect = self._open(tx, question_digest)
            team = serving(tx, row, self._c._specialists)
            if team is None or reviewer not in [member.principal for member in team.reviewers]:
                raise PolicyError("not_a_reviewer", "this principal does not review the task")
            c._require_independent(reviewer, question.asked_by)
            if effect["status"] != "done":
                raise PolicyError(ReasonCode.CONFLICT, "only an answer can be disputed")
            self._set(tx, question_digest, "escalated")
            c._note(tx, row, "answer_disputed", reviewer, [question_digest, effect["result"], reason[:500]])
            return self._view(tx, question_digest)

    def settle(self, question_digest: str, operator: Principal, *, keep: bool, reason: str) -> Consultation:
        """An operator keeps a disputed answer, or closes the question in any state. Closing stops a call that runs."""
        c = self._c
        c._require_operator(operator)
        with c._journal.transaction() as tx:
            row = c._begin(tx, self._question(tx, question_digest).task_id)
            status = self._status(tx, question_digest)
            if status == "closed" and not keep:
                return self._view(tx, question_digest)
            if status == "closed" or (keep and status != "escalated"):
                raise PolicyError(ReasonCode.CONFLICT, f"a question that is {status} has no disputed answer")
            self._set(tx, question_digest, "done" if keep else "closed")
            c._note(
                tx, row, "question_settled", operator, [question_digest, "kept" if keep else "closed", reason[:500]]
            )
            return self._view(tx, question_digest)

    def look(self, question_digest: str) -> Consultation:
        with self._c._journal.transaction() as tx:
            return self._view(tx, question_digest)

    def of_task(self, task_id: str) -> tuple[Consultation, ...]:
        with self._c._journal.transaction() as tx:
            self._c._row(tx, task_id)
            rows = tx.sql.execute(
                "SELECT key FROM effects WHERE task_id = ? AND kind = ? ORDER BY token", (task_id, KIND)
            )
            return tuple(self._view(tx, row["key"]) for row in rows.fetchall())

    def document(self, question_digest: str) -> bytes:
        """The runtime's own record of the accepted answer. It is untrusted text for whoever reads it."""
        with self._c._journal.transaction() as tx:
            view = self._view(tx, question_digest)
            if view.status != "done" or view.reply is None or view.reply.document_digest is None:
                raise PolicyError("answer_not_usable", f"a question that is {view.status} has no answer to use")
            question = self._question(tx, question_digest)
            if question.about_proposal != self._c._row(tx, question.task_id)["proposal_digest"]:
                raise PolicyError("answer_outdated", "the answer is about an earlier proposal")
            return tx.get(view.reply.document_digest)

    def propose(
        self, question_digest: str, lease: Lease, files: Mapping[str, bytes], *, exposed_to_fix: bool
    ) -> TaskView:
        """Make the writer's candidate from the patch that a specialist proposed. All rules for a patch still apply.

        `files` holds the current text of the files. The specialist must have seen exactly those."""
        record = strict_loads(self.document(question_digest))
        with self._c._journal.transaction() as tx:
            question, reply = self._question(tx, question_digest), self._view(tx, question_digest).reply
        if lease.holder != question.asked_by or lease.task_id != question.task_id:
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "somebody else asked this question")
        shown = {source.sha256 for source in question.sources}
        if unseen := sorted(path for path, text in files.items() if sha256_hex(text) not in shown):
            raise PolicyError(
                ReasonCode.IDENTITY_MISMATCH, "a file is not the one that was shown", detail={"p": unseen}
            )
        output = record.get("output") if isinstance(record, dict) else None
        if reply is None or reply.state != "proposed" or not isinstance(output, dict) or output.get("tool") != _PATCH:
            raise PolicyError(ReasonCode.CONFLICT, "the specialist did not propose a patch")
        named = output["arguments"]["files"]
        texts = {item["path"]: item["text"] for item in named}
        if len(texts) != len(named):
            raise ContractError("specialist_patch_ambiguous", "one path has two texts")
        author = Provenance(reply.integration, reply.model, question_digest, exposed_to_fix)
        return self._c.propose(lease, patch_from({"files": texts}, files), author)

    # Internals ---------------------------------------------------------------------------------------------------

    def _start(self, tx: Transaction, key: str) -> _Call:
        c = self._c
        question, permit, row, effect = self._open(tx, key)
        self._may_ask(tx, row, permit, question.asked_by)
        if question.about_proposal != row["proposal_digest"]:
            raise PolicyError("question_outdated", "the proposal changed since the question was asked")
        if effect["status"] == "needs_person":
            raise PolicyError("question_needs_person", "an operator has to choose a specialist or close the question")
        if effect["status"] == "started" and tx.now < effect["deadline"]:
            raise PolicyError("effect_in_progress", "another worker may be asking this now")
        calls = tx.sql.execute("SELECT calls FROM permits WHERE digest = ?", (question.permit_digest,)).fetchone()[0]
        if calls >= permit.max_calls:
            raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "every call of the permit is used")
        version = {s.specialist_id: s.version for s in permit.specialists}
        name = self._assignment(tx, key)[0]
        offer = next(
            (o for o in self._runtime.offered() if (o.specialist_id, o.version) == (name, version.get(name or ""))),
            None,
        )
        if offer is None:
            raise PolicyError("specialist_unavailable", "the runtime does not offer this specialist now")
        task = c._load(tx, Task, row["task_digest"])
        step = _step(c._load(tx, Plan, permit.plan_digest), permit.step_id)
        left = step.budget.model_tokens - c._model_tokens(tx, row)
        if offer.model_tokens > left:
            raise PolicyError(
                ReasonCode.BUDGET_EXCEEDED, "too few model tokens are left", detail={"left": max(left, 0)}
            )
        if offer.wall_seconds > step.budget.wall_seconds:
            raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "the step has less time", detail={"field": "wall_seconds"})
        call = _Call(
            question=question,
            request=self._request(tx, question, permit, task, row, offer, key, effect["tries"] + 1),
            offer=offer,
            task=task,
            role=step.role,
            number=effect["tries"] + 1,
            token=tx.next_token(),
        )
        tx.sql.execute("UPDATE permits SET calls = calls + 1 WHERE digest = ?", (question.permit_digest,))
        tx.sql.execute(
            "UPDATE effects SET status = 'started', token = ?, deadline = ?, tries = tries + 1 WHERE key = ?",
            (call.token, tx.now + offer.wall_seconds + GRACE_SECONDS, key),
        )
        c._note(tx, row, "model_asked", question.asked_by, [row["plan_digest"], key, offer.model_tokens])
        if c._gate is not None:
            # Last, so that a refusal undoes everything above and uses up nothing.
            c._gate.start(task, _run_id(call), step.role, key, offer.wall_seconds)
        return call

    def _request(
        self, tx: Transaction, question: SpecialistQuestion, permit: ConsultationPermit, task: Task, row: sqlite3.Row,
        offer: Specialist, key: str, number: int,
    ) -> SpecialistRequest:  # fmt: skip
        proposal = self._c._load(tx, Proposal, row["proposal_digest"]) if row["proposal_digest"] else None
        author = proposal.model if proposal and proposal.proposer != question.asked_by else None
        return SpecialistRequest(
            request_id=f"consult-{digest([key, number])[:32]}",
            specialist_id=offer.specialist_id,
            version=offer.version,
            project=task.repo,
            data_class=str(task.data_class),
            text=question.text,
            sources=tuple(
                SpecialistSource(
                    s.source_id, s.kind, tx.get(s.sha256).decode("utf-8"), str(s.data_class), s.as_of, s.optional
                )
                for s in question.sources
            ),
            tools=permit.tools,
            files=len(question.paths) or None,
            figure=question.figure,
            author_weights=author.weights_digest if author else None,
        )

    def _wanted(self, call: _Call, key: str) -> Callable[[], bool]:
        def wanted() -> bool:
            try:
                with self._c._journal.transaction() as tx:
                    self._still(tx, key, call)
            except GefiModelError:
                return False
            return True

        return wanted

    def _still(self, tx: Transaction, key: str, call: _Call) -> sqlite3.Row:
        effect = self._effect(tx, key)
        if effect is None or effect["status"] != "started" or effect["token"] != call.token:
            raise PolicyError("late_result", "the call was stopped or replaced; its answer is discarded")
        self._permit(tx, call.question.permit_digest)
        row = self._live(tx, call.question.task_id)
        if row["proposal_digest"] != call.question.about_proposal:
            raise PolicyError("late_result", "the answer is about an earlier proposal")
        return row

    @staticmethod
    def _mismatch(answer: SpecialistAnswer, call: _Call) -> str | None:
        """Why the answer does not count for this call."""
        offer = call.offer
        if answer.request_id != call.request.request_id:
            return "answer_to_other_request"
        if (answer.specialist_id, answer.version) != (offer.specialist_id, offer.version):
            return "answer_of_other_specialist"
        if answer.binding_digest != offer.binding_digest:
            return "specialist_changed"
        if answer.model_tokens > offer.model_tokens:
            return "answer_over_budget"
        if answer.state in ("completed", "proposed") and answer.model is None:
            return "answer_without_model"
        weights = answer.model and answer.model.weights_digest
        if weights is not None and weights == call.request.author_weights:
            return "answer_of_the_author"
        return None

    def _accept(
        self, tx: Transaction, key: str, call: _Call, answer: SpecialistAnswer | None, problem: str | None
    ) -> Consultation:
        c = self._c
        row = self._still(tx, key, call)
        counts = answer if problem is None else None
        state = counts.state if counts else "failed"
        integration = answer.integration if answer else self._runtime.integration
        reasons = tuple(reason[:500] for reason in (counts.reasons if counts else (problem or "no_answer",)))
        reply = SpecialistReply(
            question_digest=key,
            call=call.number,
            specialist=SpecialistRef(specialist_id=call.offer.specialist_id, version=call.offer.version),
            binding_digest=call.offer.binding_digest,
            state=state,
            reasons=reasons or (() if state in _ANSWERS else ("no_reason_given",)),
            model=counts.model if counts else None,
            model_tokens=answer.model_tokens if answer else call.offer.model_tokens,
            document_digest=tx.put(answer.document) if answer else None,
            integration=integration,
            received_at=c._stamp(tx.now),
        )
        identity = tx.put(reply.canonical())
        self._set(tx, key, "done" if state in _ANSWERS else "needs_person", identity)
        tx.sql.execute("UPDATE tasks SET mock = ? WHERE task_id = ?", (c._mock(row, integration), row["task_id"]))
        c._note(tx, row, "question_answered", SERVICE, [key, state, identity])
        return self._view(tx, key)

    def _live(self, tx: Transaction, task_id: str) -> sqlite3.Row:
        row = self._c._begin(tx, task_id)
        if State(row["state"]) not in _STATES:
            raise PolicyError(ReasonCode.CONFLICT, f"a task that is {row['state']} takes no questions")
        self._c._live_authorization(tx, row)
        return row

    def _permit(self, tx: Transaction, identity: str, *, withdrawn: bool = False) -> ConsultationPermit:
        held = tx.sql.execute(
            "SELECT withdrawn FROM permits WHERE digest = ? AND kind = ?", (identity, KIND)
        ).fetchone()
        if held is None:
            raise PolicyError("permit_unknown", "no such permit")
        permit = self._c._load(tx, ConsultationPermit, identity)
        if not withdrawn:
            if held["withdrawn"]:
                raise PolicyError("permit_withdrawn", "the permit was withdrawn")
            if tx.moment >= parse_timestamp(permit.expires_at):
                raise PolicyError(ReasonCode.EXPIRED, "the permit has expired")
        return permit

    def _may_ask(self, tx: Transaction, row: sqlite3.Row, permit: ConsultationPermit, asker: Principal) -> None:
        if permit.plan_digest != row["plan_digest"]:
            raise PolicyError("permit_outdated", "the permit covers an earlier plan")
        if asker not in permit.askers:
            raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the permit does not name this asker")
        team = serving(tx, row, self._c._specialists)
        if team is not None:
            member = next((m for m in (team.writer, *team.reviewers) if m.principal == asker), None)
            if member is None or Capability.MODEL_INFER not in member.specialist.capabilities:
                raise PolicyError(ReasonCode.CAPABILITY_DENIED, "this member of the team may not use a model")

    def _open(
        self, tx: Transaction, key: str
    ) -> tuple[SpecialistQuestion, ConsultationPermit, sqlite3.Row, sqlite3.Row]:
        question = self._question(tx, key)
        row = self._live(tx, question.task_id)
        effect = self._held(tx, key)
        return question, self._permit(tx, question.permit_digest), row, effect

    def _question(self, tx: Transaction, key: str) -> SpecialistQuestion:
        self._held(tx, key)
        return self._c._load(tx, SpecialistQuestion, key)

    def _held(self, tx: Transaction, key: str) -> sqlite3.Row:
        effect = self._effect(tx, key)
        if effect is None:
            raise PolicyError(ReasonCode.NOT_FOUND, "no such question")
        return effect

    @staticmethod
    def _effect(tx: Transaction, key: str) -> sqlite3.Row | None:
        found: sqlite3.Row | None = tx.sql.execute(
            "SELECT * FROM effects WHERE key = ? AND kind = ?", (key, KIND)
        ).fetchone()
        return found

    def _status(self, tx: Transaction, key: str) -> str:
        return str(self._held(tx, key)["status"])

    @staticmethod
    def _set(tx: Transaction, key: str, status: str, result: str | None = None) -> None:
        tx.sql.execute(
            "UPDATE effects SET status = ?, result = coalesce(?, result) WHERE key = ?", (status, result, key)
        )

    @staticmethod
    def _assignment(tx: Transaction, key: str) -> tuple[str | None, str, tuple[str, ...]]:
        refs = tx.sql.execute(
            "SELECT json_extract(body, '$.refs[1]') AS name, json_extract(body, '$.refs[2]') AS why,"
            " json_extract(body, '$.refs[3]') AS names FROM events"
            " WHERE task_id = (SELECT task_id FROM effects WHERE key = ?) AND json_extract(body, '$.event') ="
            " 'question_assigned' AND json_extract(body, '$.refs[0]') = ? ORDER BY sequence DESC LIMIT 1",
            (key, key),
        ).fetchone()
        return refs["name"], refs["why"], tuple(strict_loads(refs["names"]))

    def _view(self, tx: Transaction, key: str) -> Consultation:
        effect = self._held(tx, key)
        name, why, candidates = self._assignment(tx, key)
        reply = self._c._load(tx, SpecialistReply, effect["result"]) if effect["result"] else None
        return Consultation(key, effect["status"], effect["tries"], name, why, candidates, reply)


def _step(plan: Plan, step_id: str) -> PlanStep:
    step = next((item for item in plan.steps if item.step_id == step_id), None)
    if step is None:
        raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the plan has no such step")
    if Capability.MODEL_INFER not in step.capabilities:
        raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the step may not use a model")
    return step


def _run_id(call: _Call) -> str:
    return f"{call.request.request_id}-{call.token}"


def _seldom(wanted: Callable[[], bool], seconds: float = 0.25) -> Callable[[], bool]:
    """A runtime may ask after every token. The journal is read at most four times a second, and a no stays a no."""
    last, said = float("-inf"), True

    def ask() -> bool:
        nonlocal last, said
        if said and time.monotonic() - last >= seconds:
            said, last = wanted(), time.monotonic()
        return said

    return ask
