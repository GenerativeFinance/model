"""Questions to a specialist runtime through the controller. integration: mock

First a scripted service, for every state and every crash. Then session A's real runtime with scripted models.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Generator
from dataclasses import replace
from pathlib import Path
from typing import Any

import factories
import pytest
from harness import FIXTURE_AUTHOR, Crash, Harness, diff
from inference import support
from integration.test_peers import AFTER
from integration.test_supervised import BEFORE, FILE, model_task

from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.canonical import digest, strict_loads
from gefi_model.contracts import Integration, ModelIdentity, Principal
from gefi_model.controller.attention import attention
from gefi_model.controller.consult import Consultation, ConsultationDesk
from gefi_model.controller.engine import Provenance
from gefi_model.controller.states import State
from gefi_model.controller.team import TeamDesk
from gefi_model.errors import GefiModelError
from gefi_model.plugins.specialists import RuntimeSpecialists, offline
from gefi_model.ports import Assigned, Specialist, SpecialistAnswer, SpecialistRequest, SpecialistSource

HUMAN, WRITER = factories.HUMAN, factories.WRITER
QA, SECURITY = (Principal(kind="agent", id=name) for name in ("qa", "security"))
TEAM = {"typescript": WRITER, "qa-testing": QA, "security-review": SECURITY}
TS = Specialist("typescript-engineer", "0.1", "typescript", "1" * 64, 5_000, 60)
QUANT = Specialist("python-quant-engineer", "0.1", "python-quant", "2" * 64, 5_000, 60)
MODEL = ModelIdentity(model_id="scripted", revision="r1", weights_digest="b" * 64, runtime="specialist-runtime")
CODE = SpecialistSource("round.ts", "code", BEFORE.decode(), "synthetic")


def refused(code: str, action: Callable[..., Any], *arguments: Any, **named: Any) -> None:
    with pytest.raises(GefiModelError) as error:
        action(*arguments, **named)
    assert error.value.code == code, error.value


class Service:
    """Answers as told and counts what reached it."""

    integration = Integration.MOCK

    def __init__(self) -> None:
        self.offers: tuple[Specialist, ...] = (TS, QUANT)
        self.found = Assigned("assigned", "files:files", "d" * 64, TS.specialist_id)
        self.asked: list[SpecialistRequest] = []
        self.during: Callable[[Callable[[], bool]], None] = lambda wanted: None
        self.changes: dict[str, Any] = {}

    def offered(self) -> tuple[Specialist, ...]:
        return self.offers

    def assign(self, text: str, paths: tuple[str, ...], permitted: frozenset[tuple[str, str]]) -> Assigned:
        return self.found

    def ask(self, request: SpecialistRequest, wanted: Callable[[], bool]) -> SpecialistAnswer:
        self.asked.append(request)
        self.during(wanted)
        offer = next(o for o in self.offers if o.specialist_id == request.specialist_id)
        answer = SpecialistAnswer(
            request.request_id, offer.specialist_id, offer.version, offer.binding_digest, "completed", (), MODEL, 40,
            Integration.MOCK, b'{"text":"Use halfEven"}',
        )  # fmt: skip
        return replace(answer, **self.changes)


class Room:
    def __init__(self, folder: Path, service: Any = None, *, team: bool = False, tokens: int = 60_000) -> None:
        self.h, self.service = Harness(folder / "journal.sqlite3"), service or Service()
        task = model_task(tokens)
        budget = task.budget.model_copy(update={"wall_seconds": 3_000})  # Session A lets a specialist take 300 seconds.
        self.h.to_planned(task.model_copy(update={"budget": budget}))
        if team:
            TeamDesk(self.h.controller).assign("task-1", HUMAN, TEAM)
        self.h.authorize()
        self.permit = self.allow()

    @property
    def desk(self) -> ConsultationDesk:
        return ConsultationDesk(self.h.controller, self.service)

    def allow(self, askers: tuple[Principal, ...] = (WRITER,), **changes: Any) -> str:
        with self.h.journal.transaction() as tx:
            plan = tx.sql.execute("SELECT plan_digest FROM tasks").fetchone()[0]
            steps = strict_loads(tx.get(plan))["steps"]
        given = {
            "plan_digest": plan,
            "step_id": next(s["step_id"] for s in steps if "model_infer" in s["capabilities"]),
            "specialists": ((TS.specialist_id, "0.1"), (QUANT.specialist_id, "0.1")),
            "askers": askers,
            "max_calls": 3,
            **changes,
        }
        return self.desk.permit("task-1", HUMAN, **given)

    def ask(self, text: str = "Why does this fail?", asker: Principal = WRITER, **changes: Any) -> Consultation:
        return self.desk.ask(self.permit, asker, text, **{"paths": (FILE,), "sources": (CODE,), **changes})

    def events(self) -> list[str]:
        return [event["event"] for event in self.h.journal.events("task-1")]

    def propose(self, model: ModelIdentity | None = None) -> None:
        lease = self.h.controller.acquire("task-1", WRITER)
        author = Provenance(Integration.MOCK, model, digest("prompt")) if model else FIXTURE_AUTHOR
        self.h.controller.propose(lease, diff(), author)
        self.h.controller.run_tests(lease, self.h.executor)


@pytest.fixture
def room(tmp_path: Path) -> Room:
    return Room(tmp_path)


def test_a_question_is_assigned_answered_and_never_asked_twice(room: Room) -> None:
    question = room.ask()
    assert (question.status, question.specialist_id, room.service.asked) == ("ready", TS.specialist_id, [])
    done = room.desk.run(question.question_digest)
    assert (done.status, done.calls) == ("done", 1)
    assert done.reply is not None
    assert (done.reply.model, done.reply.integration, done.reply.executed) == (MODEL, Integration.MOCK, False)
    room.h.restart()
    assert room.desk.run(question.question_digest) == done
    assert room.ask() == done, "the same question is the same document"
    assert room.desk.document(question.question_digest) == b'{"text":"Use halfEven"}'
    assert len(room.service.asked) == 1
    assert room.h.controller.view("task-1").integration is Integration.MOCK
    assert room.h.journal.verify()["tasks"] == 1


@pytest.mark.parametrize("point", ["consultation:started", "consultation:answered"])
def test_a_crash_never_doubles_a_call_and_the_lost_one_stays_counted(room: Room, point: str) -> None:
    key = room.ask().question_digest
    room.h.crash_at = point
    with pytest.raises(Crash):
        room.desk.run(key)
    room.h.restart()
    refused("effect_in_progress", room.desk.run, key)
    room.h.clock.advance(TS.wall_seconds + 31)
    assert ("effect_in_doubt", "consultation") in [(a.kind, a.detail) for a in attention(room.h.controller)]
    done = room.desk.run(key)
    assert (done.status, done.calls) == ("done", 2)
    assert room.events().count("model_asked") == 2
    assert room.events().count("question_answered") == 1


def test_a_crash_after_the_answer_was_recorded_loses_nothing(room: Room) -> None:
    key = room.ask().question_digest
    room.h.crash_at = "consultation:recorded"
    with pytest.raises(Crash):
        room.desk.run(key)
    room.h.restart()
    assert (room.desk.run(key).status, len(room.service.asked)) == ("done", 1)


def test_the_answer_of_a_replaced_call_is_discarded(room: Room) -> None:
    key = room.ask().question_digest

    def overtaken(_: Callable[[], bool]) -> None:
        room.service.during = lambda wanted: None
        room.h.clock.advance(TS.wall_seconds + 31)
        assert room.desk.run(key).status == "done"

    room.service.during = overtaken
    refused("late_result", room.desk.run, key)
    assert (room.desk.look(key).calls, room.events().count("question_answered")) == (2, 1)


def _close(room: Room, key: str) -> None:
    room.desk.settle(key, HUMAN, keep=False, reason="Not needed")


def _cancel(room: Room, _: str) -> None:
    room.h.controller.cancel("task-1", HUMAN, "Stop")


def _withdraw(room: Room, _: str) -> None:
    room.desk.withdraw(room.permit, HUMAN)


@pytest.mark.parametrize("halt", [_close, _cancel, _withdraw])
def test_an_operator_halts_a_call_that_runs(room: Room, halt: Callable[[Room, str], None]) -> None:
    key = room.ask().question_digest
    seen = []

    def stopped(wanted: Callable[[], bool]) -> None:
        halt(room, key)
        seen.append(wanted())

    room.service.during = stopped
    with pytest.raises(GefiModelError):
        room.desk.run(key)
    assert seen == [False]
    assert "question_answered" not in room.events()
    assert len(room.service.asked) == 1


def test_an_unclear_question_waits_for_an_operator(room: Room) -> None:
    room.service.found = Assigned("clarify", "rule:several_words", "d" * 64, None, (TS.specialist_id, "stranger"))
    question = room.ask()
    key = question.question_digest
    assert (question.status, question.specialist_id, question.candidates) == ("needs_person", None, (TS.specialist_id,))
    assert [a.detail for a in attention(room.h.controller) if a.kind == "question_open"] == [key]
    refused("question_needs_person", room.desk.run, key)
    refused("unauthorized_transition", room.desk.choose, key, WRITER, TS.specialist_id)
    refused("capability_denied", room.desk.choose, key, HUMAN, "stranger")
    room.desk.choose(key, HUMAN, QUANT.specialist_id)
    done = room.desk.run(key)
    assert done.reply is not None
    assert (done.status, done.reply.specialist.specialist_id) == ("done", QUANT.specialist_id)


def test_a_router_cannot_name_a_specialist_that_the_permit_does_not(room: Room) -> None:
    room.service.found = Assigned("assigned", "rule:word", "d" * 64, "stranger")
    question = room.ask()
    assert (question.status, question.specialist_id, question.why) == ("needs_person", None, "specialist_not_permitted")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"state": "abstained", "reasons": ("no_routes",), "model": None}, "no_routes"),
        ({"state": "cancelled", "reasons": ("cancelled",), "model": None}, "cancelled"),
        ({"request_id": "another"}, "answer_to_other_request"),
        ({"specialist_id": QUANT.specialist_id}, "answer_of_other_specialist"),
        ({"binding_digest": "9" * 64}, "specialist_changed"),
        ({"model_tokens": 5_001}, "answer_over_budget"),
        ({"model": None}, "answer_without_model"),
    ],
)
def test_no_usable_answer_goes_to_a_person(room: Room, changes: dict[str, Any], reason: str) -> None:
    room.service.changes = changes
    key = room.ask().question_digest
    view = room.desk.run(key)
    assert view.reply is not None
    assert (view.status, view.reply.reasons) == ("needs_person", (reason,))
    refused("answer_not_usable", room.desk.document, key)
    refused("question_needs_person", room.desk.run, key)
    room.service.changes = {}
    room.desk.choose(key, HUMAN, TS.specialist_id)
    assert room.desk.run(key).status == "done"


def test_a_fault_of_the_runtime_is_an_answer_too(room: Room) -> None:
    def broken(_: Callable[[], bool]) -> None:
        raise RuntimeError("secret detail")

    room.service.during = broken
    view = room.desk.run(room.ask().question_digest)
    assert view.reply is not None
    assert (view.status, view.reply.state, view.reply.reasons) == (
        "needs_person",
        "failed",
        ("runtime_error:RuntimeError",),
    )
    assert view.reply.model_tokens == TS.model_tokens, "without a report the whole reservation counts"


def test_who_may_ask_what(room: Room) -> None:
    refused("capability_denied", room.ask, asker=QA)
    refused("path_out_of_scope", room.ask, paths=("platform/other/x.ts",))
    refused("data_class_denied", room.ask, sources=(replace(CODE, data_class="restricted"),))
    refused("invalid_field", room.ask, sources=(CODE, CODE))
    refused("unauthorized_transition", room.allow, (HUMAN,))
    refused("identity_mismatch", room.allow, plan_digest="0" * 64)
    refused("identity_mismatch", room.allow, step_id="none")
    refused("invalid_field", room.allow, seconds=90_000)
    key = room.ask().question_digest
    room.desk.withdraw(room.permit, HUMAN)
    refused("permit_withdrawn", room.desk.run, key)
    refused("permit_withdrawn", room.ask)
    assert room.h.journal.verify()["history"] == "complete"
    assert room.service.asked == []


def test_a_permit_ends(room: Room) -> None:
    key = room.ask().question_digest
    room.h.clock.advance(3_601)
    refused("expired", room.desk.run, key)


def test_calls_and_tokens_are_reserved_before_they_are_used(tmp_path: Path) -> None:
    room = Room(tmp_path, tokens=30_000)
    with room.h.journal.transaction() as tx:
        plan = strict_loads(tx.get(tx.sql.execute("SELECT plan_digest FROM tasks").fetchone()[0]))
    tokens = next(s["budget"]["model_tokens"] for s in plan["steps"] if "model_infer" in s["capabilities"])
    room.service.offers = (replace(TS, model_tokens=tokens // 2 + 1), QUANT)
    assert room.desk.run(room.ask().question_digest).status == "done"
    refused("budget_exceeded", room.desk.run, room.ask("And this?").question_digest)
    room.service.offers = (replace(TS, model_tokens=1, wall_seconds=100_000), QUANT)
    refused("budget_exceeded", room.desk.run, room.ask("And this?").question_digest)
    room.service.offers, room.service.changes = (replace(TS, model_tokens=1), QUANT), {"model_tokens": 1}
    room.permit = room.allow(max_calls=1)
    assert room.desk.run(room.ask("One").question_digest).status == "done"
    refused("budget_exceeded", room.desk.run, room.ask("Two").question_digest)
    room.service.offers = (QUANT,)
    refused("specialist_unavailable", room.desk.run, room.desk.of_task("task-1")[1].question_digest)


def test_a_reviewer_disputes_an_answer_and_an_operator_decides(tmp_path: Path) -> None:
    room = Room(tmp_path, team=True)
    key = room.ask().question_digest
    room.desk.run(key)
    refused("not_a_reviewer", room.desk.escalate, key, WRITER, "Mine")
    assert room.desk.escalate(key, QA, "It names a function that does not exist").status == "escalated"
    refused("answer_not_usable", room.desk.document, key)
    refused("conflict", room.desk.escalate, key, SECURITY, "Again")
    room.propose()
    room.h.controller.review("task-1", room.h.evaluator)
    refused("consultation_open", room.h.controller.hand_off, "task-1")
    refused("unauthorized_transition", room.desk.settle, key, QA, keep=True, reason="Fine")
    assert room.desk.settle(key, HUMAN, keep=True, reason="It exists").status == "done"
    refused("opinion_missing", room.h.controller.hand_off, "task-1")  # The team's own rules still hold.


def test_only_the_asker_uses_a_proposed_patch(room: Room) -> None:
    room.permit = room.allow((WRITER, QA))
    lease = room.h.controller.acquire("task-1", WRITER)
    theirs, own = room.ask("One", asker=QA).question_digest, room.ask("One").question_digest
    room.desk.run(theirs)
    room.desk.run(own)
    refused("identity_mismatch", room.desk.propose, theirs, lease, {FILE: BEFORE}, exposed_to_fix=False)
    refused("conflict", room.desk.propose, own, lease, {FILE: BEFORE}, exposed_to_fix=False)


def test_an_open_question_keeps_the_packet_from_a_person(room: Room) -> None:
    room.propose()
    key = room.ask().question_digest
    room.h.controller.review("task-1", room.h.evaluator)
    refused("consultation_open", room.h.controller.hand_off, "task-1")
    room.desk.settle(key, HUMAN, keep=False, reason="Not needed")
    assert room.h.controller.hand_off("task-1").state is State.AWAITING_HUMAN


def test_another_proposal_ends_open_questions_and_outdates_answers(room: Room) -> None:
    answered, waiting = room.ask().question_digest, room.ask("Something else?").question_digest
    room.desk.run(answered)
    room.propose()
    assert room.desk.look(waiting).status == "closed"
    refused("answer_outdated", room.desk.document, answered)
    assert room.ask().question_digest != answered, "a question about another proposal is another question"


def test_a_model_does_not_judge_its_own_work(tmp_path: Path) -> None:
    room = Room(tmp_path)
    room.permit = room.allow((WRITER, SECURITY))
    room.propose(MODEL)
    own = room.desk.run(room.ask("Is it right?").question_digest)
    assert (own.status, room.service.asked[-1].author_weights) == ("done", None)
    other = room.desk.run(room.ask("Is it right?", asker=SECURITY).question_digest)
    assert other.reply is not None
    assert room.service.asked[-1].author_weights == MODEL.weights_digest
    assert (other.status, other.reply.reasons) == ("needs_person", ("answer_of_the_author",))


def test_a_model_without_its_prompt_is_refused_before_the_tests_run(room: Room) -> None:
    lease = room.h.controller.acquire("task-1", WRITER)
    refused("inconsistent_contract", room.h.controller.propose, lease, diff(), Provenance(Integration.MOCK, MODEL))
    assert room.h.controller.view("task-1").attempt == 0


# Session A's runtime


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(support.LIMITS, "max_output_tokens", 2048)
    monkeypatch.setitem(support.LIMITS, "context_tokens", 4096)


PATCH = {"calls": [{"name": "propose_patch", "arguments": {"files": [{"path": FILE, "text": AFTER}]}}]}


@pytest.mark.usefixtures("limits")
def test_a_specialist_writes_the_candidate_and_a_person_gets_the_packet(tmp_path: Path) -> None:
    room, _ = real(tmp_path, PATCH)
    room.permit = room.allow(tools=("propose_patch",))
    key = room.ask("Round half to even").question_digest
    done = room.desk.run(key)
    assert done.reply is not None
    assert done.reply.state == "proposed"
    room.h.restart()  # The answer is durable, so the writer can go on after a crash without asking again.
    lease = room.h.controller.acquire("task-1", WRITER)
    refused("identity_mismatch", room.desk.propose, key, lease, {FILE: b"changed\n"}, exposed_to_fix=False)
    room.desk.propose(key, lease, {FILE: BEFORE}, exposed_to_fix=False)
    refused("answer_outdated", room.desk.propose, key, lease, {FILE: BEFORE}, exposed_to_fix=False)
    room.h.controller.run_tests(lease, room.h.executor)
    room.h.controller.review("task-1", room.h.evaluator)
    room.h.controller.hand_off("task-1")
    packet, patch = room.h.controller.packet("task-1")
    assert AFTER.encode() in patch
    assert (packet.proposal.model, packet.proposal.prompt_digest) == (done.reply.model, key)
    assert packet.integration is Integration.MOCK


def real(folder: Path, *script: Any) -> tuple[Room, Any]:
    kit: Any = importlib.import_module("inference.test_runtime")
    home = folder / "models"
    home.mkdir()
    first = script[0] if script and isinstance(script[0], MockBackend) else script
    world = kit.World(home, first, script if first is script else ())
    return Room(folder, RuntimeSpecialists(world.runtime), tokens=200_000), world


@pytest.mark.usefixtures("limits")
def test_the_real_runtime_answers_with_its_model_named(tmp_path: Path) -> None:
    room, world = real(tmp_path, {"text": "It rounds half up."})
    question = room.ask()
    assert (question.specialist_id, question.why) == ("typescript-engineer", "files:files")
    done = room.desk.run(question.question_digest)
    assert done.reply is not None
    assert done.reply.model is not None
    assert (done.status, done.reply.state) == ("done", "completed")
    session = world.sessions[done.reply.model.model_id]
    assert done.reply.model.revision == session.profile["digest"]
    record = strict_loads(room.desk.document(question.question_digest))
    assert (record["output"]["text"], record["qualified"]) == ("It rounds half up.", False)
    assert digest(strict_loads(room.desk.document(question.question_digest))) == done.reply.document_digest


@pytest.mark.usefixtures("limits")
def test_the_real_runtime_stops_when_an_operator_does(tmp_path: Path) -> None:
    told: list[Callable[[], None]] = []

    class Told(MockBackend):
        def stream(self, *args: Any) -> Generator[Any]:
            for event in super().stream(*args):
                for tell in told:
                    tell()
                yield event

    room, world = real(tmp_path, Told([{"text": "one two three"}]))
    key = room.ask().question_digest
    told.append(lambda: told.clear() or _cancel(room, key))  # type: ignore[func-returns-value]
    refused("conflict", room.desk.run, key)
    assert world.opened == ["first"], "no other model starts"
    assert room.h.controller.view("task-1").state is State.CANCELLED


def test_without_a_model_a_question_ends_with_a_person(tmp_path: Path) -> None:
    kit: Any = importlib.import_module("inference.test_runtime")
    room = Room(tmp_path, offline(kit.BINDINGS), tokens=200_000)
    view = room.desk.run(room.ask().question_digest)
    assert view.reply is not None
    assert (view.status, view.reply.state, view.reply.model) == ("needs_person", "abstained", None)
    assert any(reason.startswith("evaluation_missing:") for reason in view.reply.reasons)


def test_the_real_router_asks_back(tmp_path: Path) -> None:
    kit: Any = importlib.import_module("inference.test_runtime")
    room = Room(tmp_path, offline(kit.BINDINGS))
    question = room.ask("Hello", paths=())
    assert (question.status, question.why) == ("needs_person", "rule:no_word")
