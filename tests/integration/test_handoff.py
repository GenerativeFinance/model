"""Work that agents pass to each other, against the controller's own journal. integration: mock"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import factories
import pytest
from harness import FIXTURE_AUTHOR, Harness, diff, make_task

from gefi_model.contracts import FailureReason, Principal
from gefi_model.controller.handoff import HandoffDesk
from gefi_model.controller.states import State
from gefi_model.controller.team import TeamDesk
from gefi_model.errors import GefiModelError

HUMAN, WRITER = factories.HUMAN, factories.WRITER
SCOUT, PLANNER, QA, SECURITY = (Principal(kind="agent", id=name) for name in ("scout", "planner", "qa", "security"))
OPEN = (FailureReason(code="unclear", message="The rule for zero is not written down"),)


def refused(code: str, action: Callable[..., Any], *arguments: Any, **named: Any) -> None:
    with pytest.raises(GefiModelError) as error:
        action(*arguments, **named)
    assert error.value.code == code, error.value


class Line:
    def __init__(self, folder: Path, *, team: bool = False) -> None:
        self.h = Harness(folder / "journal.sqlite3")
        self.h.to_planned()
        if team:
            members = {"typescript": WRITER, "qa-testing": QA, "security-review": SECURITY}
            TeamDesk(self.h.controller).assign("task-1", HUMAN, members)
        self.h.authorize()

    @property
    def desk(self) -> HandoffDesk:
        return HandoffDesk(self.h.controller)

    def column(self, name: str) -> str:
        with self.h.journal.transaction() as tx:
            return str(tx.sql.execute(f"SELECT {name} FROM tasks").fetchone()[0])  # noqa: S608 - names in this file

    def give(self, giver: Principal, receiver: Principal, *stages: str, **changes: Any) -> str:
        given = {"stages": stages, "evidence": (self.column("task_digest"),), **changes}
        return self.desk.give("task-1", giver, receiver, **given)

    def to_coding(self) -> str:
        """Research, planning, coding. Returns the handoff with which the writer got the work."""
        first = self.give(SCOUT, PLANNER, "research", "planning", open_points=OPEN)
        assert self.desk.take(first, PLANNER).open_points == OPEN
        second = self.give(PLANNER, WRITER, "planning", "coding", previous=first, paths=(factories.SCOPE,))
        self.desk.take(second, WRITER)
        return second

    def propose(self) -> str:
        self.lease = self.h.controller.acquire("task-1", WRITER)
        self.h.controller.propose(self.lease, diff(), FIXTURE_AUTHOR)
        self.h.controller.run_tests(self.lease, self.h.executor)
        return self.column("proposal_digest")


@pytest.fixture
def line(tmp_path: Path) -> Line:
    return Line(tmp_path)


def test_work_goes_from_research_to_a_person_and_the_chain_shows_it(tmp_path: Path) -> None:
    line = Line(tmp_path, team=True)
    coding = line.to_coding()
    proposal = line.propose()
    about = {"previous": coding, "proposal_digest": proposal, "evidence": (proposal, line.column("execution_digest"))}
    parts = [
        line.give(WRITER, QA, "coding", "testing", **about),
        line.give(WRITER, SECURITY, "coding", "security", **about),
    ]
    line.h.controller.review("task-1", line.h.evaluator)
    refused("handoff_open", line.h.controller.hand_off, "task-1")
    for part, who in zip(parts, (QA, SECURITY), strict=True):
        line.desk.take(part, who)
        TeamDesk(line.h.controller).give("task-1", who, proposal)
    line.h.restart()
    assert line.h.controller.hand_off("task-1").state is State.AWAITING_HUMAN
    chain = line.desk.chain("task-1")
    assert [(d.from_stage, d.to_stage, taken) for _, d, taken in chain] == [
        ("research", "planning", True),
        ("planning", "coding", True),
        ("coding", "testing", True),
        ("coding", "security", True),
    ]
    assert line.h.journal.verify()["tasks"] == 1


def test_nobody_codes_and_judges(line: Line) -> None:
    coding = line.to_coding()
    proposal = line.propose()
    about = {"previous": coding, "proposal_digest": proposal}
    again = Principal(kind="service", id=WRITER.id.upper())
    refused("invalid_field", line.give, WRITER, again, "coding", "planning", **about)
    refused("self_review", line.give, WRITER, again, "coding", "review", **about)
    testing = line.give(WRITER, QA, "coding", "testing", **about)
    line.desk.take(testing, QA)
    refused("self_review", line.give, QA, WRITER, "testing", "review", previous=testing, proposal_digest=proposal)
    back = line.give(QA, PLANNER, "testing", "coding", previous=testing, proposal_digest=proposal, open_points=OPEN)
    line.desk.take(back, PLANNER)
    refused("self_review", line.give, PLANNER, QA, "planning", "coding", previous=back, proposal_digest=proposal)


def test_a_judge_does_not_start_to_code(line: Line) -> None:
    coding = line.to_coding()
    proposal = line.propose()
    testing = line.give(WRITER, QA, "coding", "testing", previous=coding, proposal_digest=proposal)
    line.desk.take(testing, QA)
    security = line.give(QA, SECURITY, "testing", "security", previous=testing, proposal_digest=proposal)
    line.desk.take(security, SECURITY)
    refused("self_review", line.give, SECURITY, QA, "security", "coding", previous=security, proposal_digest=proposal)


def test_the_team_of_the_operator_keeps_its_parts(tmp_path: Path) -> None:
    line = Line(tmp_path, team=True)
    first = line.give(SCOUT, PLANNER, "research", "planning")
    line.desk.take(first, PLANNER)
    refused("not_in_the_team", line.give, PLANNER, SCOUT, "planning", "coding", previous=first)


def test_only_work_that_was_taken_is_passed_on(line: Line) -> None:
    first = line.give(SCOUT, PLANNER, "research", "planning")
    assert line.give(SCOUT, PLANNER, "research", "planning") == first
    refused("identity_mismatch", line.give, PLANNER, WRITER, "planning", "coding", previous=first)
    refused("identity_mismatch", line.desk.take, first, WRITER)
    line.desk.take(first, PLANNER)
    line.desk.take(first, PLANNER)
    assert [event["event"] for event in line.h.journal.events("task-1")].count("work_taken") == 1
    refused("conflict", line.give, PLANNER, WRITER, "planning", "coding")
    refused("identity_mismatch", line.give, SCOUT, WRITER, "planning", "coding", previous=first)
    refused("conflict", line.give, PLANNER, QA, "planning", "testing", previous=first)
    refused("not_found", line.desk.take, "0" * 64, PLANNER)


def test_evidence_and_paths_belong_to_the_task(line: Line) -> None:
    refused("evidence_unknown", line.give, SCOUT, PLANNER, "research", "planning", evidence=("0" * 64,))
    other = make_task("task-2", scope="platform/packages/other/src")
    line.h.controller.submit(other)
    refused("evidence_unknown", line.give, SCOUT, PLANNER, "research", "planning", evidence=(other.digest(),))
    refused("invalid_field", line.give, SCOUT, PLANNER, "research", "planning", evidence=())
    refused("path_out_of_scope", line.give, SCOUT, PLANNER, "research", "planning", paths=("platform/other",))
    refused("identity_mismatch", line.give, SCOUT, PLANNER, "research", "planning", proposal_digest="1" * 64)


def test_another_proposal_makes_a_handoff_outdated(line: Line) -> None:
    coding = line.to_coding()
    proposal = line.propose()
    testing = line.give(WRITER, QA, "coding", "testing", previous=coding, proposal_digest=proposal)
    line.h.controller.revise(line.lease, "Something else")
    refused("handoff_outdated", line.desk.take, testing, QA)
    line.h.controller.propose(line.lease, diff(new="evenHalf(x)"), FIXTURE_AUTHOR)
    line.h.controller.run_tests(line.lease, line.h.executor)
    line.h.controller.review("task-1", line.h.evaluator)
    assert line.h.controller.hand_off("task-1").state is State.AWAITING_HUMAN, "nobody waits for the old one"


def test_an_operator_ends_a_handoff_that_nobody_takes(line: Line) -> None:
    coding = line.to_coding()
    proposal = line.propose()
    testing = line.give(WRITER, QA, "coding", "testing", previous=coding, proposal_digest=proposal)
    line.h.controller.review("task-1", line.h.evaluator)
    refused("unauthorized_transition", line.desk.withdraw, testing, WRITER)
    line.desk.withdraw(testing, HUMAN)
    refused("handoff_withdrawn", line.desk.take, testing, QA)
    refused("conflict", line.desk.withdraw, testing, HUMAN)
    assert line.h.controller.hand_off("task-1").state is State.AWAITING_HUMAN


def test_a_task_that_ended_passes_nothing_on(line: Line) -> None:
    first = line.give(SCOUT, PLANNER, "research", "planning")
    line.h.controller.cancel("task-1", HUMAN, "Stop")
    refused("conflict", line.desk.take, first, PLANNER)
