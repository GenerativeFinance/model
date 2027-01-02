"""One supervised question to the specialist on invented data. integration: mock

The components are the real ones of sessions A, D and E. The check of explanations belongs to a later branch of session
D. Where it is not installed, the tests that need its verdict say so and are skipped, and the others prove that the run
then hands over the calculation alone.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.canonical import canonical_bytes, digest
from gefi_model.cli import main
from gefi_model.contracts import ContractRegistry
from gefi_model.controller import specialist_run as runs
from gefi_model.controller.specialist_run import Found, Interrupted, Outcome, RunStore, SpecialistTask
from gefi_model.errors import GefiModelError
from gefi_model.evaluation.corporate import reference
from gefi_model.plugins import specialist_rehearsal as command

Json = dict[str, Any]
NOW, SOON, LATE = "2026-12-28T10:00:00Z", "2026-12-28T10:15:00Z", "2026-12-28T11:00:00Z"
CHECKER = importlib.util.find_spec("gefi_model.evaluation.explanation") is not None
CALLS = ("calculation", "inference")


class Stop(BaseException):
    """The process ends here. It is no error that anybody could catch."""


class Room:
    def __init__(self, folder: Path, held: Json | None = None) -> None:
        self.held = held or command.fixture()
        self.task = command.example(self.held, "run-1")
        self.path = folder / "state" / "runs.sqlite3"
        self.store = RunStore(self.path)
        self.parts = command.FixtureParts(self.held)
        self.time, self.count = NOW, 0

    def grant(self, task: SpecialistTask | None = None, until: str = SOON) -> str:
        self.count += 1
        return self.store.authorize(task or self.task, "operator-1", NOW, until, str(self.count))

    def run(self, task: SpecialistTask | None = None, grant: str | None = None, parts: Any = None) -> Outcome:
        chosen = task or self.task
        return runs.perform(self.store, chosen, grant or self.grant(chosen), parts or self.parts, now=lambda: self.time)

    @property
    def calls(self) -> tuple[int, int]:
        return self.parts.engine_calls, self.parts.model_calls


@pytest.fixture
def room(tmp_path: Path) -> Room:
    return Room(tmp_path)


def changed(task: SpecialistTask, **new: Any) -> SpecialistTask:
    return SpecialistTask.model_validate({**task.to_wire(), **new}, strict=False)


def reasons(done: Outcome) -> list[str]:
    return [why for step in done.record.steps for why in (*step.refused, *step.unavailable)]


def refuses(code: str, call: Callable[..., object], *args: Any, **more: Any) -> None:
    with pytest.raises(GefiModelError) as caught:
        call(*args, **more)
    assert caught.value.code == code


class Judged(command.FixtureParts):
    """The parts with a check that always says the same, so the run is tested on both sides of a verdict."""

    def __init__(self, held: Json, *verdicts: Found) -> None:
        super().__init__(held)
        self.verdicts = list(verdicts)

    def explanation(self, task: SpecialistTask, calculated: Any, explained: Any, now: str) -> Found:
        return self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]


GOOD = Found({"verdict": digest("accepted")})


# The whole way


def test_two_clean_runs_give_the_same_record(tmp_path: Path) -> None:
    first, second = Room(tmp_path / "a"), Room(tmp_path / "b")
    done, again = first.run(), second.run()
    assert done.record.digest() == again.record.digest()
    assert done.record.outcome == ("explained" if CHECKER else "calculation_only"), reasons(done)
    assert first.calls == (1, 1)
    assert done.record.consumed.model_dump() == {
        "engine_calls": 1, "model_calls": 1, "model_tokens": 39, "unknown_calls": 0,
    }  # fmt: skip
    assert (done.record.qualifies, done.record.integration) == ("nothing", "mock")


def test_the_record_holds_no_question_no_amount_and_no_text(room: Room) -> None:
    done = room.run()
    text = json.dumps(done.record.to_wire())
    for private in (room.held["question"], "220000", "500000", "5000.00", "plans no hire", "operator-1"):
        assert private not in text
    assert done.answer is not None
    assert done.answer["calculation"]["answer"]["projection"]["points"][6]["closingMinor"] == "-220000"
    assert done.record.delivered == digest(done.answer)
    assert "closingMinor" not in repr(done)


@pytest.mark.skipif(not CHECKER, reason="session D's check of explanations is not in this tree")
def test_an_explanation_with_one_wrong_cent_is_not_shown(tmp_path: Path) -> None:
    held = command.fixture()
    held["reply"]["claims"][0]["value"]["minor"] = "-220001"
    done = Room(tmp_path, held).run()
    assert done.record.outcome == "calculation_only"
    assert "explanation_rejected:wrong_value" in reasons(done)
    assert done.answer is not None
    assert done.answer["explanation"] is None


def test_without_the_check_the_calculation_stands_alone(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(command.FixtureParts, "_checker", lambda _: None)
    done = room.run()
    assert (done.record.outcome, reasons(done)) == ("calculation_only", ["validator_missing"])
    assert done.answer is not None
    assert done.answer["explanation"] is None


def test_an_accepted_explanation_is_shown_and_judged_again_before_that(room: Room) -> None:
    done = room.run(parts=Judged(room.held, GOOD))
    assert done.record.outcome == "explained"
    assert done.answer is not None
    assert done.answer["explanation"]["claims"] == room.held["reply"]["claims"]
    other = changed(room.task, run_key="run-2")
    late = room.run(other, parts=Judged(room.held, GOOD, Found({}, (), ["explanation_rejected:wrong"])))
    assert (late.record.outcome, late.answer) == ("refused", None)
    assert reasons(late) == ["explanation_no_longer_accepted"]


def test_a_check_that_fails_costs_the_explanation_and_not_the_calculation(room: Room) -> None:
    class Broken(command.FixtureParts):
        def explanation(self, task: SpecialistTask, calculated: Any, explained: Any, now: str) -> Found:
            raise OSError

    done = room.run(parts=Broken(room.held))
    assert (done.record.outcome, reasons(done)) == ("calculation_only", ["component_unavailable"])


def test_a_check_of_another_version_is_not_believed(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    class Other:
        RULE = "gefi.model.explanation-score.v3"

    monkeypatch.setattr("importlib.import_module", lambda name: Other)
    refuses("validator_version_unknown", room.parts._checker)


# Refusals, each without a call


def without(name: str) -> Callable[[Json], None]:
    return lambda held: held["policy"]["withdrawn"].append(name)


def put(part: str, key: str, value: Any) -> Callable[[Json], None]:
    return lambda held: held[part].__setitem__(key, value)


SCOPE = {"tenant": "tenant-b", "principal": "somebody", "purpose": "marketing", "model_version": "runway-2.0.0"}


@pytest.mark.parametrize(
    ("scope", "reason"),
    [
        ("tenant", "tenant_not_permitted"),
        ("principal", "principal_not_permitted"),
        ("purpose", "principal_not_permitted"),
        ("model_version", "version_not_current"),
    ],
)
def test_another_scope_is_refused_without_a_call(room: Room, scope: str, reason: str) -> None:
    asked = changed(room.task, scope={**room.task.scope.model_dump(), scope: SCOPE[scope]})
    done = room.run(asked)
    assert reasons(done) == [reason]
    assert (done.record.outcome, done.answer, room.calls) == ("refused", None, (0, 0))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"specialist": "gf-m39-rehearsal"}, "profile_unknown"),
        ({"product_sha": "f" * 40}, "product_revision_changed"),
        ({"evidence": [{"name": "note", "digest": "0" * 64}]}, "evidence_unknown:note"),
        ({"evidence": [{"name": "other", "digest": "0" * 64}]}, "evidence_unknown:other"),
        ({"question": "Write a poem about the sea."}, "route_abstained"),
        ({"question": "How long is our runway if expenses double?"}, "route_clarify"),
        ({"question": "What is our runway?"}, "fixture_question_unsupported"),
        ({"entity": "another-company"}, "fixture_entity_mismatch"),
        ({"period": "2031"}, "fixture_period_mismatch"),
        ({"currency": "EUR"}, "fixture_currency_mismatch"),
        ({"evidence": ()}, "evidence_required:note"),
    ],
)
def test_another_task_is_refused_without_a_call(room: Room, change: Json, reason: str) -> None:
    done = room.run(changed(room.task, **change))
    assert reason in reasons(done)
    assert (done.answer, room.calls) == (None, (0, 0))


@pytest.mark.parametrize("name", ["engine", "model", "policy", "profile"])
def test_what_was_pinned_must_be_what_is_installed(room: Room, name: str) -> None:
    pins = [{"name": p.name, "digest": "0" * 64 if p.name == name else p.digest} for p in room.task.pins]
    done = room.run(changed(room.task, pins=pins))
    assert (reasons(done), room.calls) == ([f"{name}_changed"], (0, 0))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (without("note"), "evidence_withdrawn:note"),
        (without("balances"), "evidence_withdrawn:balances"),
        (put("data", "usable_until", NOW), "evidence_expired:balances"),
        (put("model", "cleared_until", NOW), "model_not_cleared"),
        (put("model", "data_classes", ["public"]), "model_not_cleared"),
        (put("register", "import_closure", "incomplete"), "import_closure_incomplete"),
        (put("profile", "operation", "GF-M32/valuation"), "fixture_operation_unsupported"),
        (put("data", "cash", "5000.001"), "input_cash_precision_invalid"),
        (put("input", "sourceObservedOn", "2025-12-30"), "input_vintage_mismatch"),
        (lambda held: held["input"]["cash"].__setitem__("currency", "EUR"), "input_currency_mismatch"),
        (lambda held: held["evidence"][0].__setitem__("available_at", NOW), "evidence_not_available:note"),
        (lambda held: held["evidence"][0].__setitem__("tenant", "tenant-b"), "evidence_of_another_tenant:note"),
        (lambda held: held["evidence"][0].__setitem__("expires_at", NOW), "evidence_expired:note"),
    ],
)
def test_a_right_that_is_missing_stops_before_a_call(
    tmp_path: Path, change: Callable[[Json], None], reason: str
) -> None:
    held = command.fixture()
    change(held)
    room = Room(tmp_path, held)
    done = room.run()
    assert (reasons(done), room.calls) == ([reason], (0, 0))


@pytest.mark.parametrize("moment", ["calculation", "inference", "delivery"])
@pytest.mark.parametrize("change", [without("note"), put("model", "cleared_until", NOW)])
def test_what_ends_during_a_run_counts_from_then_on(
    tmp_path: Path, moment: str, change: Callable[[Json], None]
) -> None:
    """The policy digest is pinned as well, so a withdrawal may show as either reason. No later call is made."""
    held = command.fixture()
    room = Room(tmp_path, held)
    before = {"calculation": "selection", "inference": "calculation", "delivery": "explanation"}[moment]
    real = getattr(room.parts, before)

    def then(*args: Any) -> Found:
        found: Found = real(*args)
        change(held)
        return found

    setattr(room.parts, before, then)
    done = room.run()
    assert (done.record.outcome, done.answer) == ("refused", None)
    assert next(step.step for step in done.record.steps if step.state == "refused") == moment
    assert room.calls == {"calculation": (0, 0), "inference": (1, 0), "delivery": (1, 1)}[moment]


def test_a_known_result_that_differs_ends_the_run_before_the_model(tmp_path: Path) -> None:
    held = command.fixture()
    held["known"]["projection.points.6.closingMinor"] = "-220001"
    room = Room(tmp_path, held)
    done = room.run()
    assert reasons(done) == ["known_result_differs:projection.points.6.closingMinor"]
    assert (room.calls, done.record.consumed.engine_calls) == ((1, 0), 1)


def test_an_unavailable_right_does_not_allow_a_calculation(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(room.parts, "rights", lambda *_: Found(unavailable=("rights_backend_unavailable",)))
    done = room.run()
    assert reasons(done) == ["rights_backend_unavailable"]
    assert (done.answer, room.calls) == (None, (0, 0))


def test_the_authorization_also_binds_the_calculation_inputs(room: Room) -> None:
    grant = room.grant()
    room.held["input"]["cash"]["growthPpm"] = 100_000
    done = room.run(grant=grant)
    assert reasons(done) == ["profile_changed"]
    assert (done.answer, room.calls) == (None, (0, 0))


def test_an_independent_check_rejects_an_incorrect_intermediate_posting(
    room: Room, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = reference.answer

    def broken(operation: str, value: Json) -> Json:
        output = original(operation, value)
        output["value"]["projection"]["periods"][0]["outflowsMinor"] = "220001"
        return output

    monkeypatch.setattr(reference, "answer", broken)
    done = room.run()
    assert reasons(done) == ["independent_calculation_disagrees"]
    assert (done.answer, room.calls) == (None, (1, 0))


def test_changed_calculation_request_is_not_forwarded_to_inference(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    original = room.parts.calculation

    def stale(*args: Any) -> Found:
        result = original(*args)
        return Found({**result.evidence, "input": "0" * 64}, output=result.output)

    monkeypatch.setattr(room.parts, "calculation", stale)
    done = room.run()
    assert reasons(done) == ["calculation_request_changed"]
    assert (done.answer, room.calls) == (None, (1, 0))


def test_a_separately_authorized_payment_sensitivity_uses_exact_postings(tmp_path: Path) -> None:
    held = command.fixture()
    held["input"]["cash"]["monthlyPaymentsMinor"] = "230000"
    held["known"]["projection.points.6.closingMinor"] = "-280000"
    done = Room(tmp_path, held).run()
    assert done.answer is not None
    assert done.record.outcome == "calculation_only"  # The original script is stale for this scenario.
    projection = done.answer["calculation"]["answer"]["projection"]
    assert [row["closingMinor"] for row in projection["periods"]] == [
        str(500_000 - (month + 1) * 130_000) for month in range(6)
    ]
    assert "Horizon closing cash: USD -2800.00" in command.runway_summary(done.answer)


# Budgets


@pytest.mark.parametrize(
    ("budget", "reason", "calls"),
    [
        ({"engine_calls": 0}, "engine_calls", (0, 0)),
        ({"model_calls": 0}, "model_calls", (1, 0)),
        ({"model_tokens": 0}, "model_tokens", (1, 0)),
        ({"model_tokens": 1_024}, "model_tokens", (1, 1)),  # The answer may take that much, and there is a question.
        ({"output_bytes": 100}, "output_bytes", (1, 0)),
    ],
)
def test_a_budget_ends_the_run(room: Room, budget: Json, reason: str, calls: tuple[int, int]) -> None:
    done = room.run(changed(room.task, budget={**room.task.budget.model_dump(), **budget}))
    assert (reasons(done), done.answer, room.calls) == ([f"budget_exceeded:{reason}"], None, calls)


class Hangs(MockBackend):
    """A model that begins to answer and then says nothing more until somebody stops it."""

    def stream(self, req: Any, tools: Any, timeout: float) -> Any:
        self.cancelled = False
        self.requests.append(req)
        yield {"type": "text", "text": "{"}
        while not self.cancelled:
            time.sleep(0.005)
        raise Refusal("transport_interrupted")


def test_a_model_that_hangs_is_stopped_and_its_whole_reserve_counts(room: Room) -> None:
    parts = command.FixtureParts(room.held, Hangs())
    task = changed(room.task, budget={**room.task.budget.model_dump(), "wall_ms": 1_000})
    began = time.monotonic()
    done = room.run(task, parts=parts)
    assert time.monotonic() - began < 10
    assert (reasons(done), done.answer) == (["request_timeout"], None)
    assert 1_024 < done.record.consumed.model_tokens <= task.budget.model_tokens
    assert room.run(task, parts=parts).repeated
    assert parts.model_calls == 1


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ({"text": "The runway is five months."}, "model_reply_malformed"),
        ({"text": '{"claims":[],"claims":[]}'}, "model_reply_malformed"),
        ({"text": '{"claims":[],"advice":"buy"}'}, "model_reply_malformed"),
        ({"text": '{"claims":"none"}'}, "model_reply_malformed"),
        ({"refuse": "transport_interrupted"}, "transport_interrupted"),
        ({"calls": [{"name": "send_money", "arguments": {}}]}, "tool_call_without_tools"),
        ({"text": "word " * 2_000}, "model_reply_malformed"),
    ],
)
def test_a_reply_that_is_no_list_of_claims_is_not_used(room: Room, reply: Json, reason: str) -> None:
    done = room.run(parts=command.FixtureParts(room.held, MockBackend([reply])))
    assert (reasons(done), done.answer) == ([reason], None)
    assert done.record.consumed.model_tokens > 0


def test_the_model_sees_the_question_the_answer_and_the_named_evidence_and_no_name(room: Room) -> None:
    model = MockBackend([{"text": '{"claims":[]}'}])
    room.run(parts=command.FixtureParts(room.held, model))
    (asked,) = model.requests
    text = json.dumps(asked["messages"])
    for part in (room.held["question"], "-220000", "plans no hire"):
        assert part in text
    for private in ("operator-1", room.task.scope.principal, room.task.scope.tenant):
        assert private not in text
    assert asked["tools"] == []


def test_the_time_of_all_starts_counts(room: Room) -> None:
    ticks = iter(range(10_000))
    task = changed(room.task, budget={**room.task.budget.model_dump(), "wall_ms": 3_500})
    grant = room.grant(task)
    done = runs.perform(room.store, task, grant, room.parts, now=lambda: NOW, clock=lambda: float(next(ticks)))
    assert (reasons(done), room.calls) == (["budget_exceeded:wall_ms"], (1, 0))


# Authorization


def test_an_authorization_is_for_one_start_of_one_task_in_its_time(room: Room) -> None:
    other = changed(room.task, run_key="run-2")
    refuses("grant_unknown", room.run, grant="0" * 64)
    refuses("grant_of_another_task", room.run, other, grant=room.grant())
    used = room.grant()
    room.run(grant=used)
    refuses("grant_of_another_task", room.run, other, grant=used)
    spent = room.grant(other)
    room.store.begin(other, spent, NOW)
    refuses("grant_used", room.run, other, grant=spent)
    third = changed(room.task, run_key="run-3")
    grant = room.grant(third)
    room.time = SOON
    refuses("grant_expired", room.run, third, grant=grant)
    room.time = "2026-12-28T09:59:59Z"
    refuses("grant_expired", room.run, third, grant=grant)
    refuses("self_authorization", room.store.authorize, third, "analyst", NOW, SOON, "n")
    assert room.calls == (1, 1)
    assert room.store.db.execute("SELECT count(*) FROM runs WHERE run='run-3'").fetchone() == (0,)


@pytest.mark.parametrize("moment", ["selection", "calculation", "inference", "explanation"])
@pytest.mark.parametrize("how", ["expired", "revoked", "disabled"])
def test_an_authorization_that_ends_interrupts_and_a_new_one_goes_on(room: Room, moment: str, how: str) -> None:
    grant = room.grant()
    real = getattr(room.parts, moment)

    def then(*args: Any) -> Found:
        found: Found = real(*args)
        if how == "expired":
            room.time = SOON
        elif how == "revoked":
            room.store.revoke(grant)
        else:
            room.store.disable(True)
        return found

    setattr(room.parts, moment, then)
    with pytest.raises(Interrupted) as caught:
        room.run(grant=grant)
    assert caught.value.code in ("grant_expired", "grant_revoked", "specialist_runs_disabled")
    refuses("specialist_runs_disabled" if how == "disabled" else "grant_used" if how != "expired" else "grant_expired",
            room.run, grant=grant) if how != "revoked" else refuses("grant_revoked", room.run, grant=grant)  # fmt: skip
    setattr(room.parts, moment, real)
    room.time = NOW
    room.store.disable(False)
    assert room.run().record.outcome != "refused"
    assert room.calls == (1, 1)


def test_a_cancel_ends_the_run_for_good(room: Room) -> None:
    real = room.parts.calculation

    def then(*args: Any) -> Found:
        room.store.cancel("run-1")
        return real(*args)

    setattr(room.parts, "calculation", then)  # noqa: B010
    done = room.run()
    assert (reasons(done), done.answer, room.calls) == (["run_cancelled"], None, (1, 0))
    assert room.run().repeated
    refuses("run_ended", room.store.cancel, "run-1")
    refuses("run_unknown", room.store.cancel, "run-9")


# Interruptions and repeats


def test_an_ended_run_is_shown_again_and_calls_nothing(room: Room) -> None:
    done = room.run()
    again = runs.perform(room.store, room.task, "", room.parts, now=lambda: LATE)
    assert (again.record, again.repeated, again.answer, room.calls) == (done.record, True, None, (1, 1))
    refuses("run_key_taken", room.run, changed(room.task, period="2027"))


def crash(room: Room, write: int, after: bool) -> bool:
    """End the process at one write to the store. False when the run had fewer writes."""
    real, writing, seen = room.store._add, room.store.writing, [0]

    def add(*args: Any) -> None:
        seen[0] += 1
        if seen[0] == write and not after:
            raise Stop
        real(*args)

    @contextmanager
    def keep() -> Iterator[None]:
        before = seen[0]
        with writing():
            yield
        if before < seen[0] == write and after:
            raise Stop

    vars(room.store).update(_add=add, writing=keep)
    try:
        room.run()
    except Stop:
        return True
    finally:
        del room.store._add, room.store.writing
    return False


def test_an_interruption_at_any_write_never_repeats_a_call(tmp_path: Path) -> None:
    """The steps write nine times: seven steps and the beginning of two calls, less the delivery, and the end."""
    clean = Room(tmp_path / "clean").run().record
    ends = []
    for write in range(1, 20):
        for after in (False, True):
            room = Room(tmp_path / f"{write}-{after}")
            if not crash(room, write, after):
                continue
            room.store.close()
            room.store = RunStore(room.path)
            done = room.run()
            assert room.calls[0] <= 1
            assert room.calls[1] <= 1
            ends.append((write, after, done.record.outcome))
            if done.record.outcome == "refused":
                assert reasons(done)[0].startswith("call_outcome_unknown:")
                assert done.record.consumed.unknown_calls == 1
            else:
                assert done.record.digest() == clean.digest()
    # Only where a call was begun and its answer not kept does nobody know what happened.
    assert [end[:2] for end in ends if end[2] == "refused"] == [(4, True), (5, False), (6, True), (7, False)]
    assert max(write for write, _, _ in ends) == 9


@pytest.mark.parametrize(("step", "write"), [("calculation", 5), ("inference", 7)])
def test_resume_preserves_a_recorded_refusal(room: Room, step: str, write: int) -> None:
    original = getattr(room.parts, step)

    def refuse(*args: Any) -> Found:
        original(*args)
        return Found(refused=("test_refusal",))

    setattr(room.parts, step, refuse)
    assert crash(room, write, after=True)
    room.store.close()
    room.store = RunStore(room.path)
    calls = room.calls
    done = room.run()
    assert (reasons(done), done.answer, room.calls) == (["test_refusal"], None, calls)
    assert done.record.consumed.unknown_calls == 0


def test_output_limit_covers_the_delivered_envelope(room: Room) -> None:
    done = room.run()
    assert done.answer is not None
    budget = len(canonical_bytes(done.answer)) - 1
    task = changed(room.task, run_key="smaller", budget={**room.task.budget.model_dump(), "output_bytes": budget})
    refused = room.run(task)
    assert (reasons(refused), refused.answer, room.calls) == (["budget_exceeded:output_bytes"], None, (2, 2))


@pytest.mark.parametrize("boundary", ["arm", "end"])
def test_revocation_before_the_store_commits_blocks_call_or_delivery(room: Room, boundary: str) -> None:
    grant = room.grant()
    original = getattr(room.store, boundary)

    def revoke(*args: Any) -> Any:
        room.store.revoke(grant)
        return original(*args)

    setattr(room.store, boundary, revoke)
    refuses("grant_revoked", room.run, grant=grant)
    assert room.calls == ((0, 0) if boundary == "arm" else (1, 1))
    assert room.store.ended(room.task) is None
    setattr(room.store, boundary, original)
    assert room.run().answer is not None
    assert room.calls == (1, 1)


def test_a_lost_model_call_costs_the_whole_token_budget(room: Room) -> None:
    def lost(*args: Any) -> Found:
        raise Stop

    setattr(room.parts, "inference", lost)  # noqa: B010
    with pytest.raises(Stop):
        room.run()
    done = room.run()
    assert reasons(done) == ["call_outcome_unknown:inference"]
    assert done.record.consumed.model_tokens == room.task.budget.model_tokens


def test_what_changed_between_two_starts_is_noticed(tmp_path: Path) -> None:
    room = Room(tmp_path)
    assert crash(room, 4, after=False)
    room.held["data"]["cutoff"] = "2026-01-16T00:00:00Z"
    done = room.run()
    assert (reasons(done), room.calls) == (["profile_changed"], (0, 0))


def test_a_route_that_changed_between_two_starts_is_noticed(room: Room) -> None:
    assert crash(room, 4, after=False)
    setattr(room.parts, "selection", lambda *_: Found({"route": digest("another")}))  # noqa: B010
    done = room.run()
    assert (reasons(done), room.calls) == (["evidence_changed:selection"], (0, 0))


def test_what_changed_during_a_run_is_noticed_before_the_next_call(room: Room) -> None:
    real = room.parts.calculation

    def then(*args: Any) -> Found:
        found: Found = real(*args)
        room.held["data"]["known_at"] = "2026-01-03T00:00:00Z"
        return found

    setattr(room.parts, "calculation", then)  # noqa: B010
    done = room.run()
    assert (reasons(done), room.calls) == (["profile_changed"], (1, 0))


def test_a_run_whose_last_steps_were_cut_off_does_not_call_again(room: Room) -> None:
    assert crash(room, 7, after=True)
    with sqlite3.connect(room.path) as other:
        assert other.execute("DELETE FROM events WHERE step='inference'").rowcount == 2
    refuses("run_record_altered", room.run)
    assert room.calls == (1, 1)


def test_an_answer_over_its_budget_is_not_kept(room: Room) -> None:
    room.run(changed(room.task, budget={**room.task.budget.model_dump(), "model_tokens": 1_024}))
    (last,) = [e for e in room.store.events("run-1") if (e.step, e.state) == ("inference", "done")]
    assert last.body["output"] is None


def test_an_answer_that_comes_after_a_new_start_is_thrown_away(room: Room) -> None:
    real, inner = room.parts.calculation, []

    def slow(*args: Any) -> Found:
        setattr(room.parts, "calculation", real)  # noqa: B010
        inner.append(room.run())
        return real(*args)

    setattr(room.parts, "calculation", slow)  # noqa: B010
    with pytest.raises(Interrupted) as caught:
        room.run()
    assert caught.value.code == "run_superseded"
    assert reasons(inner[0]) == ["call_outcome_unknown:calculation"]
    assert room.run().record == inner[0].record


def test_a_step_that_is_written_during_a_check_is_no_damage(room: Room) -> None:
    room.store.begin(room.task, room.grant(), NOW)
    room.store.add("run-1", 1, "identity", "done", {"open": []})
    writer = RunStore(room.path)
    writer.db.execute("PRAGMA busy_timeout=0")
    refused: list[str] = []

    def between(statement: str) -> None:
        if "FROM events" in statement and not refused:
            try:
                writer.add("run-1", 1, "rights", "done", {"open": []})
                refused.append("written")
            except Interrupted as error:
                refused.append(error.code)

    room.store.db.set_trace_callback(between)
    assert [event.step for event in room.store.events("run-1")] == ["identity"]
    room.store.db.set_trace_callback(None)
    assert refused == ["run_store_busy"]
    writer.add("run-1", 1, "rights", "done", {"open": []})
    writer.close()
    assert [event.step for event in room.store.events("run-1")] == ["identity", "rights"]


def test_many_starts_at_once_call_once(tmp_path: Path) -> None:
    room = Room(tmp_path)
    grants = [room.grant() for _ in range(6)]
    parts = [command.FixtureParts(room.held) for _ in grants]
    ends: list[str] = []

    def one(place: int) -> None:
        store = RunStore(room.path)
        try:
            done = runs.perform(store, room.task, grants[place], parts[place], now=lambda: NOW)
            ends.append(done.record.outcome)
        except GefiModelError as error:
            ends.append(error.code)
        finally:
            store.close()

    threads = [threading.Thread(target=one, args=(place,)) for place in range(len(grants))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(ends) == len(grants)
    assert set(ends) <= {"refused", "calculation_only", "explained", "run_superseded", "run_ended"}
    assert sum(part.model_calls for part in parts) <= 1
    # A start that began a call and was then replaced may have calculated. Nobody calculates a second time after it.
    assert sum(part.engine_calls for part in parts) <= 1


# The store


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE events SET body=replace(body, '\"open\":[]', '\"open\":[ ]') || '' WHERE seq=99",
        "UPDATE events SET state='begun' WHERE seq=1",
        "UPDATE events SET body=CAST('{}' AS BLOB) WHERE seq=1",
        "UPDATE events SET step='rights' WHERE seq=0",
        "DELETE FROM events WHERE seq=1",
        "DELETE FROM events WHERE seq=(SELECT max(seq) FROM events)",
        "UPDATE runs SET task=CAST('{}' AS BLOB)",
        "UPDATE runs SET record=CAST(replace(CAST(record AS TEXT), 'calculation_only', 'explained') AS BLOB)"
        " WHERE CAST(record AS TEXT) LIKE '%calculation_only%'",
        "UPDATE runs SET record=NULL",
    ],
)
def test_an_edited_run_is_not_believed(room: Room, edit: str) -> None:
    room.run(parts=Judged(room.held, Found({}, (), ["explanation_rejected:wrong"])))
    with sqlite3.connect(room.path) as other:
        touched = other.execute(edit).rowcount
    if not touched:
        assert "seq=99" in edit  # The control: an edit that hits nothing changes nothing.
        assert room.run().repeated
        return
    refuses("run_record_altered", room.run)


def test_the_store_is_private_and_a_file_that_is_no_store_is_refused(room: Room, tmp_path: Path) -> None:
    assert room.path.stat().st_mode & 0o777 == 0o600
    assert room.path.parent.stat().st_mode & 0o777 == 0o700
    room.path.parent.chmod(0o755)
    refuses("private_state_unsafe", RunStore, room.path)
    room.path.parent.chmod(0o700)
    other = room.path.with_name("other")
    other.write_bytes(b"this is no database, but it is long enough to look at" * 40)
    other.chmod(0o600)
    refuses("run_store_unreadable", RunStore, other)


# The fixture


@pytest.mark.parametrize(
    "spoil",
    [
        lambda held: held.pop("register"),
        lambda held: held["policy"].pop("withdrawn"),
        lambda held: held["policy"].update(typo=held["policy"].pop("withdrawn")),
        lambda held: held.__setitem__("schema", "gefi.model.specialist-fixture.v2"),
        lambda held: held.__setitem__("evidence", [{"id": "note"}]),
        lambda held: held["evidence"][0].update(available_at="whenever"),
        lambda held: held.__setitem__("known", {}),
        lambda held: held.__setitem__("as_of", 5),
        lambda held: held.__setitem__("input", []),
    ],
)
def test_a_malformed_fixture_is_refused(tmp_path: Path, spoil: Callable[[Json], Any]) -> None:
    held = copy.deepcopy(command.fixture())
    spoil(held)
    (tmp_path / "f.json").write_text(json.dumps(held))
    refuses("fixture_malformed", command.fixture, tmp_path / "f.json")


def test_text_that_is_no_document_and_a_missing_asset_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "f.json").write_text("[1")
    refuses("fixture_malformed", command.fixture, tmp_path / "f.json")
    monkeypatch.setattr(command, "ASSET", "fixtures/none.json")
    refuses("package_asset_missing", command.fixture)


# The command


class Shell:
    def __init__(self, folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.folder, self.capsys = folder, capsys
        self.config = folder / "c.toml"
        self.config.write_text(f'state_dir = "{folder / "state"}"\noperators = ["operator-1", "analyst"]\n')

    def __call__(self, *words: str) -> tuple[int, Json]:
        code = main(["--config", str(self.config), "specialist-rehearsal", *words])
        text = self.capsys.readouterr()
        found: Json = json.loads(text.out or text.err)
        return code, found.get("error", found)

    def task(self, run_key: str) -> str:
        code, found = self("example", run_key)
        assert code == 0
        path = self.folder / f"{run_key}.json"
        path.write_text(json.dumps(found))
        return str(path)


@pytest.fixture
def shell(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Shell:
    return Shell(tmp_path, capsys)


def test_no_backend_is_the_default_and_a_real_one_is_missing(shell: Shell) -> None:
    task = shell.task("run-1")
    code, found = shell("run", task)
    assert (code, found["why"][0]["code"], found["calls"]) == (1, "specialist_backend_disabled", 0)
    code, found = shell("run", task, "--backend", "local")
    assert (code, found["outcome"], found["calls"]) == (1, "unavailable", 0)
    assert [item["needs"] for item in found["missing"]] == [need[0] for need in command.NEEDED_FOR_LOCAL]
    assert not (shell.folder / "state").exists()


def test_the_command_from_the_task_to_the_answer(shell: Shell) -> None:
    task, answer = shell.task("run-1"), shell.folder / "answer.json"
    summary = shell.folder / "runway.txt"
    code, found = shell("run", task, "--backend", "fixture")
    assert (code, found["why"][0]["code"]) == (1, "grant_unknown")
    assert shell("authorize", task, "--operator", "stranger")[1]["code"] == "operator_unknown"
    assert shell("authorize", task, "--operator", "analyst")[1]["code"] == "self_authorization"
    assert shell("authorize", task, "--operator", "operator-1", "--minutes", "1441")[1]["code"] == "grant_too_long"
    _, grant = shell("authorize", task, "--operator", "operator-1")
    code, found = shell(
        "run",
        task,
        "--backend",
        "fixture",
        "--grant",
        grant["grant"],
        "--answer",
        str(answer),
        "--summary",
        str(summary),
    )
    assert (code, found["ok"], found["answer_written"], found["measured"]["cost"]) == (0, True, True, "unavailable")
    assert answer.stat().st_mode & 0o777 == 0o600
    assert found["summary_written"]
    assert summary.stat().st_mode & 0o777 == 0o600
    text = summary.read_text()
    assert "Opening cash: USD 5000.00" in text
    assert "Horizon closing cash: USD -2200.00" in text
    kept = json.loads(answer.read_text())
    assert kept["calculation"]["digest"] in text
    assert digest(kept) == found["run"]["delivered"]
    assert "-2200.00" not in json.dumps(found)
    code, again = shell("run", task, "--backend", "fixture")
    assert (code, again["repeated"], again["record_digest"]) == (0, True, found["record_digest"])
    assert shell("show", "run-1")[1]["run"] == found["run"]
    code, refused = shell("run", task, "--backend", "fixture", "--answer", str(answer))
    assert (code, refused["code"]) == (1, "answer_file_exists")
    assert shell("cancel", "run-1")[1]["code"] == "run_ended"


def test_an_operator_switches_the_runs_off_and_takes_back(shell: Shell) -> None:
    task = shell.task("run-1")
    grant = shell("authorize", task, "--operator", "operator-1")[1]["grant"]
    assert shell("disable")[1] == {"specialist_runs": "disabled"}
    code, found = shell("run", task, "--backend", "fixture", "--grant", grant)
    assert (code, found["outcome"], found["why"][0]["code"]) == (1, "interrupted", "specialist_runs_disabled")
    shell("enable")
    shell("revoke", grant)
    code, found = shell("run", task, "--backend", "fixture", "--grant", grant)
    assert (code, found["why"][0]["code"]) == (1, "grant_revoked")
    assert shell("revoke", "0" * 64)[1]["code"] == "grant_unknown"


def test_every_reason_that_the_run_gives_is_explained() -> None:
    known = runs.explain(["budget_exceeded:model_tokens", "evidence_withdrawn:note", "something_else"])
    assert known[0]["means"] == "A limit of the task was reached."
    assert known[2]["means"].startswith("No description")
    assert all(text.endswith(".") for pair in runs.HELP.values() for text in pair)


def test_a_task_that_is_not_strict_is_refused(room: Room) -> None:
    registry = ContractRegistry((SpecialistTask,))
    wire = room.task.to_wire()
    refuses("unknown_field", registry.parse_value, {**wire, "backend": "local"})
    refuses("inconsistent_contract", registry.parse_value, {**wire, "pins": wire["pins"][1:]})
    refuses("inconsistent_contract", registry.parse_value, {**wire, "evidence": wire["evidence"] * 2})
