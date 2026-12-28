"""The specialist roster, and what the controller enforces once a team is assigned. integration: mock"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import factories
import pytest
from harness import FIXTURE_AUTHOR, MANIFEST, Harness, diff, make_task

from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.contracts import FailureReason, Integration, Principal
from gefi_model.controller.attention import attention
from gefi_model.controller.states import State
from gefi_model.controller.team import TeamDesk, read_roster, roster, writer_for
from gefi_model.errors import GefiModelError

QA, SECURITY = (Principal(kind="agent", id=name) for name in ("qa", "security"))
TEAM = {"typescript": factories.WRITER, "qa-testing": QA, "security-review": SECURITY}
BAD = (FailureReason(code="check_failed", message="It fails"),)


def refused(code: str, action: Callable[..., Any], *arguments: Any, **named: Any) -> None:
    with pytest.raises(GefiModelError) as error:
        action(*arguments, **named)
    assert error.value.code == code, error.value


class Crew:
    def __init__(self, folder: Path) -> None:
        self.h = Harness(folder / "journal.sqlite3")
        self.h.to_planned()

    @property
    def desk(self) -> TeamDesk:
        return TeamDesk(self.h.controller)

    def ready(self, patch: bytes | None = None) -> str:
        """Assigned, authorized, proposed, tested and replayed. Returns the digest of the proposal."""
        self.desk.assign("task-1", factories.HUMAN, TEAM)
        self.h.authorize()
        self.lease = self.h.controller.acquire("task-1", factories.WRITER)
        return self.attempt(patch or diff())

    def attempt(self, patch: bytes) -> str:
        c = self.h.controller
        c.propose(self.lease, patch, FIXTURE_AUTHOR)
        c.run_tests(self.lease, self.h.executor)
        assert c.review("task-1", self.h.evaluator).state is State.REVIEWED
        now = self.desk.look("task-1")[1]
        assert now is not None
        return now.proposal_digest

    def agree(self, proposal: str) -> None:
        for principal in (QA, SECURITY):
            self.desk.give("task-1", principal, proposal)


@pytest.fixture
def crew(tmp_path: Path) -> Crew:
    return Crew(tmp_path)


# The roster ----------------------------------------------------------------------------------------------------------


def test_nine_specialists_and_none_claims_to_be_qualified() -> None:
    assert [s.specialist_id for s in roster().specialists] == [
        "financial-model-engineering", "infrastructure", "python", "qa-testing", "quantitative-research", "rust",
        "security-review", "software-engineering", "typescript",
    ]  # fmt: skip
    assert {s.status for s in roster().specialists} == {"rehearsal"}
    assert all({"credential", "holdout_label"} <= set(s.knowledge.never) for s in roster().specialists)


def _entry(wire: dict[str, Any], name: str) -> dict[str, Any]:
    return next(s for s in wire["specialists"] if s["specialist_id"] == name)


@pytest.mark.parametrize(
    ("name", "changes"),
    [
        ("typescript", {"reviewed_by": []}),
        ("typescript", {"reviewed_by": ["typescript"]}),
        ("typescript", {"reviewed_by": ["python"]}),  # Somebody who can write.
        ("typescript", {"paths": ["platform/infra"]}),
        ("typescript", {"roles": ["emperor"]}),
        ("rust", {"capabilities": ["patch_propose", "repo_read"], "paths": ["platform/circuits"]}),
        ("security-review", {"tools": ["propose_patch"]}),
        ("infrastructure", {"capabilities": ["infra_apply"]}),
        ("python", {"paths": ["platform/services/quant-engine"]}),  # Taken by another specialist.
        ("python", {"limits": {"max_risk": "low", "max_attempts": 9, "max_files": 1, "max_patch_bytes": 1}}),
        ("qa-testing", {"knowledge": {"kinds": ["credential"], "never": ["credential"]}}),
        ("qa-testing", {"qualified": True}),
    ],
)
def test_a_roster_that_gives_too_much_is_refused(name: str, changes: dict[str, Any]) -> None:
    wire = roster().to_wire()
    _entry(wire, name).update(changes)
    refused("roster_invalid", read_roster, json.dumps(wire).encode())


def test_the_nearest_specialist_writes_and_mixed_work_is_split() -> None:
    assert writer_for(["platform/services/quant-engine/tests/x.py"]).specialist_id == "python"
    assert writer_for(["platform/services/quant-engine/x.py"]).specialist_id == "financial-model-engineering"
    refused("needs_decomposition", writer_for, ["platform/apps/web", "docs"])
    refused("path_out_of_scope", writer_for, ["platform/services/zk-verifier/src"])


# The assignment ------------------------------------------------------------------------------------------------------


def test_only_an_operator_assigns_a_whole_and_separate_team(crew: Crew) -> None:
    assign = crew.desk.assign
    human = Principal(kind="human", id="somebody")
    refused("unauthorized_transition", assign, "task-1", QA, TEAM)
    refused("team_incomplete", assign, "task-1", factories.HUMAN, {k: v for k, v in TEAM.items() if v != QA})
    refused("self_review", assign, "task-1", factories.HUMAN, {**TEAM, "qa-testing": factories.WRITER})
    same = Principal(kind="service", id=factories.WRITER.id.upper())
    refused("self_review", assign, "task-1", factories.HUMAN, {**TEAM, "qa-testing": same})
    refused("unauthorized_transition", assign, "task-1", factories.HUMAN, {**TEAM, "qa-testing": human})
    refused("two_writers", assign, "task-1", factories.HUMAN, {**TEAM, "python": Principal(kind="agent", id="py")})
    refused("not_found", assign, "task-1", factories.HUMAN, {**TEAM, "emperor": Principal(kind="agent", id="x")})
    refused("not_found", crew.desk.look, "task-1")
    team = assign("task-1", factories.HUMAN, TEAM)
    assert team.writer.specialist.specialist_id == "typescript"


def test_a_withdrawn_specialist_joins_no_team(crew: Crew) -> None:
    wire = roster().to_wire()
    _entry(wire, "qa-testing")["status"] = "withdrawn"
    crew.h.specialists = read_roster(json.dumps(wire).encode())
    crew.h.restart()
    refused("specialist_withdrawn", crew.desk.assign, "task-1", factories.HUMAN, TEAM)


@pytest.mark.parametrize("name", ["qa-testing", "typescript"])
def test_a_specialist_withdrawn_later_stops_the_task(crew: Crew, name: str) -> None:
    proposal = crew.ready()
    crew.agree(proposal)
    wire = roster().to_wire()
    _entry(wire, name)["status"] = "withdrawn"
    crew.h.specialists = read_roster(json.dumps(wire).encode())
    crew.h.restart()
    c = crew.h.controller
    refused("specialist_withdrawn", c.hand_off, "task-1")
    refused("specialist_withdrawn", crew.desk.give, "task-1", QA, proposal)
    c.release(crew.lease)
    refused("specialist_withdrawn", c.acquire, "task-1", factories.WRITER)
    assert crew.desk.look("task-1")[0].writer.principal == factories.WRITER, "a person can still read it"


def test_a_withdrawn_writer_cannot_use_an_old_lease(crew: Crew) -> None:
    crew.desk.assign("task-1", factories.HUMAN, TEAM)
    crew.h.authorize()
    lease = crew.h.controller.acquire("task-1", factories.WRITER)
    wire = roster().to_wire()
    _entry(wire, "typescript")["status"] = "withdrawn"
    crew.h.specialists = read_roster(json.dumps(wire).encode())
    crew.h.restart()
    refused("specialist_withdrawn", crew.h.controller.propose, lease, diff(), FIXTURE_AUTHOR)


def test_a_new_plan_needs_a_new_team(crew: Crew) -> None:
    h = crew.h
    crew.desk.assign("task-1", factories.HUMAN, TEAM)
    h.clock.advance(5)
    h.controller.plan("task-1", TemplatePlanner(MANIFEST.test_ids, h.clock), MANIFEST)
    h.authorize()
    refused("team_outdated", h.controller.acquire, "task-1", factories.WRITER)
    crew.desk.assign("task-1", factories.HUMAN, TEAM)
    h.controller.acquire("task-1", factories.WRITER)
    refused("lease_conflict", crew.desk.assign, "task-1", factories.HUMAN, TEAM)


# Opinions and escalations --------------------------------------------------------------------------------------------


def test_the_packet_waits_for_every_opinion_also_after_a_restart(crew: Crew) -> None:
    refused("not_found", crew.desk.look, "task-1")
    proposal = crew.ready()
    refused("opinion_missing", crew.h.controller.hand_off, "task-1")
    refused("not_a_reviewer", crew.desk.give, "task-1", factories.WRITER, proposal)
    refused("not_a_reviewer", crew.desk.give, "task-1", Principal(kind="service", id=QA.id), proposal)
    refused("identity_mismatch", crew.desk.give, "task-1", QA, "0" * 64)
    refused("invalid_field", crew.desk.give, "task-1", QA, proposal, escalations=("figure_without_source",))
    crew.desk.give("task-1", QA, proposal)
    crew.h.clock.advance(3)
    crew.desk.give("task-1", QA, proposal)  # The same again changes nothing.
    refused("conflict", crew.desk.give, "task-1", QA, proposal, findings=BAD, objection=True)
    crew.h.restart()
    refused("opinion_missing", crew.h.controller.hand_off, "task-1")
    crew.desk.give("task-1", SECURITY, proposal)
    assert crew.h.controller.hand_off("task-1").state is State.AWAITING_HUMAN
    assert [e["event"] for e in crew.h.journal.events("task-1")].count("opinion_given") == 2


def test_only_the_writer_takes_the_lease(crew: Crew) -> None:
    crew.desk.assign("task-1", factories.HUMAN, TEAM)
    crew.h.authorize()
    refused("not_the_writer", crew.h.controller.acquire, "task-1", QA)
    assert crew.h.controller.acquire("task-1", factories.WRITER).holder == factories.WRITER


def test_an_objection_needs_a_new_candidate_with_new_opinions(crew: Crew) -> None:
    proposal = crew.ready()
    crew.desk.give("task-1", QA, proposal, findings=BAD, objection=True)
    crew.desk.give("task-1", SECURITY, proposal)
    refused("objection_open", crew.h.controller.hand_off, "task-1")
    crew.h.controller.revise(crew.lease, "Quality assurance objects")
    second = crew.attempt(diff(new="toEven(x)"))
    assert second != proposal
    refused("opinion_missing", crew.h.controller.hand_off, "task-1")
    crew.agree(second)
    refused("escalation_open", crew.h.controller.hand_off, "task-1")  # The last attempt, which nobody has to notice.
    assert [(a.kind, a.detail) for a in attention(crew.h.controller)] == [("escalated", "attempts_used_up")]
    answer = crew.desk.answer
    refused("unauthorized_transition", answer, "task-1", QA, second, ("attempts_used_up",), go_on=True, reason="x")
    for wrong in ((), ("data_not_public",), ("attempts_used_up", "data_not_public")):
        refused("identity_mismatch", answer, "task-1", factories.HUMAN, second, wrong, go_on=True, reason="x")
    answer("task-1", factories.HUMAN, second, ("attempts_used_up",), go_on=True, reason="Read it")
    assert crew.h.controller.hand_off("task-1").state is State.AWAITING_HUMAN


def test_a_stop_of_the_operator_holds_for_that_proposal(crew: Crew) -> None:
    proposal = crew.ready()
    crew.desk.give("task-1", QA, proposal)
    crew.desk.give("task-1", SECURITY, proposal, escalations=("access_widened",))
    refused("escalation_open", crew.h.controller.hand_off, "task-1")
    crew.desk.answer("task-1", factories.HUMAN, proposal, ("access_widened",), go_on=False, reason="Too much")
    refused("escalation_stopped", crew.h.controller.hand_off, "task-1")
    refused("identity_mismatch", crew.desk.answer, "task-1", factories.HUMAN, proposal, ("access_widened",),
            go_on=True, reason="Changed my mind")  # fmt: skip


def test_an_opinion_never_makes_work_against_a_mock_real(crew: Crew) -> None:
    proposal = crew.ready()
    crew.desk.give("task-1", QA, proposal, integration=Integration.INTEGRATED)
    crew.desk.give("task-1", SECURITY, proposal)
    assert crew.h.controller.view("task-1").integration == "mock"


def test_a_task_without_a_team_works_as_before(tmp_path: Path) -> None:
    h = Harness(tmp_path / "other.sqlite3")
    h.to_planned(make_task())
    h.authorize()
    assert h.to_awaiting(h.controller.acquire("task-1", factories.WRITER)).state is State.AWAITING_HUMAN
