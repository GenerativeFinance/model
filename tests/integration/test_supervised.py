"""The controller together with session 4's operating limits, session 6's local inference and the rehearsals."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import factories
import pytest
from harness import FIXTURE_AUTHOR, MANIFEST, Harness, diff, make_task
from inference import support
from node_support import node_or_skip

from gefi_model.adapters.inference.backend import LocalInference
from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.contracts import Capability, Integration, Plan, PlanStep, Task
from gefi_model.controller import Controller, Journal
from gefi_model.controller.planning import SpecialistPlanner
from gefi_model.controller.states import State
from gefi_model.controller.writer import _prompt, write_with_model
from gefi_model.errors import GefiModelError
from gefi_model.ops.drill import BUILD, Site
from gefi_model.pilots.rehearsal import load, make_product, rehearse
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.teamwork import load_team, rehearse_team
from gefi_model.plugins.rehearsal import OperationsGate
from gefi_model.ports import RetrievedSource

REHEARSAL = Path(__file__).resolve().parents[2] / "pilots" / "rehearsal"
TEAM = REHEARSAL.with_name("team")
FAMILIES = REHEARSAL.with_name("families")
FILE = f"{factories.SCOPE}/round.ts"
BEFORE = b"export const r = Math.round(x);\n"


def refused(code: str, action: Any, *arguments: Any, **named: Any) -> None:
    with pytest.raises(GefiModelError) as error:
        action(*arguments, **named)
    assert error.value.code == code, error.value


# Operating limits ----------------------------------------------------------------------------------------------------


class Gated:
    """The usual harness with a gate over real operations and synthetic keys."""

    def __init__(self, folder: Path) -> None:
        self.h = Harness(folder / "journal.sqlite3")
        site = Site(folder / "ops", now=int(self.h.clock.now.timestamp()))
        self.operations = site.operations(None)
        site.release(self.operations)
        self.gate = OperationsGate(self.operations, BUILD)
        self.h.controller = Controller(
            self.h.journal, self.h.settings, operators=frozenset({factories.HUMAN.id}), gate=self.gate
        )


@pytest.fixture
def gated(tmp_path: Path) -> Gated:
    return Gated(tmp_path)


def test_every_test_run_is_reserved_and_settled(gated: Gated) -> None:
    gated.h.to_awaiting()
    assert len(gated.gate.runs) == 1
    assert gated.operations.events.open_runs() == []


def test_a_halt_before_the_run_uses_up_nothing(gated: Gated) -> None:
    h, lease = gated.h, gated.h.to_authorized()
    h.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    gated.operations.emergency_halt()
    refused("not_ready", h.controller.run_tests, lease, h.executor)
    assert h.executor.runs == {}
    assert h.controller.view("task-1").state is State.PROPOSED
    h.controller.release(lease)  # No operation was left open.


def test_a_halt_during_the_run_voids_a_good_result(gated: Gated) -> None:
    h, lease = gated.h, gated.h.to_authorized()
    h.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    run = h.executor.execute

    def halted(request: Any, blobs: Any) -> Any:
        gated.operations.emergency_halt()
        return run(request, blobs)

    h.executor.execute = halted  # type: ignore[method-assign]
    view = h.controller.run_tests(lease, h.executor)
    assert view.state is State.AUTHORIZED
    assert h.journal.events("task-1")[-1]["failure"]["code"] == "attempt_closed"


# A local model writes ------------------------------------------------------------------------------------------------


def model_task(tokens: int = 60_000) -> Task:
    task = make_task()
    budget = factories.budget(max_attempts=2, model_tokens=tokens)
    capabilities = (*task.capabilities, Capability.MODEL_INFER)
    return task.model_copy(update={"capabilities": capabilities, "budget": budget})


@pytest.fixture
def backend() -> Iterator[Any]:
    """Session 6's real session, budget and port. Only the model's words are written down."""
    opened = []

    def make(*replies: str) -> LocalInference:
        folder = tempfile.TemporaryDirectory()
        session = support.session(folder.name, script=[{"text": text} for text in replies])
        session.load()
        opened.append((session, folder))
        return LocalInference(session)

    yield make
    for session, folder in opened:
        session.unload()
        folder.cleanup()


def answer(text: str, path: str = FILE) -> str:
    return json.dumps({"files": {path: text}})


def test_a_model_answer_becomes_a_checked_candidate(tmp_path: Path, backend: Any) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    lease = h.to_authorized(model_task())
    model = backend(answer("export const r = halfEven(x);\n"))
    view = write_with_model(h.controller, lease, model, {FILE: BEFORE}, exposed_to_fix=False, max_output_tokens=64)
    assert (view.state, view.integration) == (State.PROPOSED, Integration.MOCK)
    h.controller.run_tests(lease, h.executor)
    h.controller.review("task-1", h.evaluator)
    h.controller.hand_off("task-1")
    packet, patch = h.controller.packet("task-1")
    assert patch == diff()
    assert packet.proposal.model == model.describe()
    assert "no_model" not in {reason.code for reason in packet.qualification_blockers}


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        ("Sure! " + answer("x\n"), "model_answer_invalid"),
        (answer("x\n", "platform/ci/gate.mjs"), "model_answer_invalid"),
        (answer("no newline"), "model_answer_invalid"),
        (answer(BEFORE.decode()), "model_answer_invalid"),
        (json.dumps({"files": {}, "approve": True}), "model_answer_invalid"),
    ],
)
def test_an_unusable_answer_proposes_nothing(tmp_path: Path, backend: Any, reply: str, code: str) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    lease = h.to_authorized(model_task())
    ask = (h.controller, lease, backend(reply), {FILE: BEFORE})
    refused(code, write_with_model, *ask, exposed_to_fix=False, max_output_tokens=64)
    view = h.controller.view("task-1")
    assert (view.state, view.attempt) == (State.AUTHORIZED, 0)


def test_a_model_needs_the_capability_the_tokens_and_the_scope(tmp_path: Path, backend: Any) -> None:
    model = backend("not json")
    plain = Harness(tmp_path / "a.sqlite3")
    refused(
        "capability_denied", write_with_model, plain.controller, plain.to_authorized(), model, {}, exposed_to_fix=False
    )
    reserved = len(_prompt(model_task(), {FILE: BEFORE}, "")) + 64
    h = Harness(tmp_path / "b.sqlite3")
    lease = h.to_authorized(model_task(tokens=3 * reserved * 3 // 2))
    ask = (h.controller, lease, model)
    refused("path_out_of_scope", write_with_model, *ask, {"platform/x.ts": b"\n"}, exposed_to_fix=False)
    refused("model_answer_invalid", write_with_model, *ask, {FILE: BEFORE}, exposed_to_fix=False, max_output_tokens=64)
    # The first call reserved two thirds of the step's tokens, and a useless answer gives none back.
    refused("budget_exceeded", write_with_model, *ask, {FILE: BEFORE}, exposed_to_fix=False, max_output_tokens=64)


# A planner that knows only the repository ----------------------------------------------------------------------------


class RepositoryPlanner(TemplatePlanner):
    """The role names and capabilities that session 2's `IndexPlanner` uses."""

    def plan(self, task: Task, sources: tuple[RetrievedSource, ...], revision: int) -> Plan:
        plan = super().plan(task, sources, revision)
        names = {"propose": "implementer", "test": "test-runner", "review": "independent-reviewer"}
        steps: Sequence[PlanStep] = plan.steps
        writing = {"capabilities": (Capability.PATCH_PROPOSE,)}
        changed = [
            s.model_copy(update={"role": names[s.step_id], **(writing if s.step_id == "propose" else {})})
            for s in steps
        ]
        return plan.model_copy(update={"steps": tuple(changed), "test_ids": (*plan.test_ids, "platform/other.test.ts")})


def test_a_repository_plan_is_fitted_to_the_specialists(tmp_path: Path) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    task = model_task()
    h.controller.submit(task)
    h.controller.scope(task.task_id)
    inner = RepositoryPlanner(MANIFEST.test_ids, h.clock)
    refused("not_found", h.controller.plan, task.task_id, inner, MANIFEST)
    assert h.controller.plan(task.task_id, SpecialistPlanner(inner, MANIFEST), MANIFEST).state is State.PLANNED
    plan = SpecialistPlanner(inner, MANIFEST).plan(task, (), 1)
    assert [step.role for step in plan.steps] == ["typescript", "test-runner", "reviewer"]
    assert Capability.MODEL_INFER in plan.steps[0].capabilities
    assert "platform/other.test.ts" in plan.unknowns[-1]


# Journals of the first version ---------------------------------------------------------------------------------------


def test_a_version_1_journal_is_extended_and_keeps_its_events(tmp_path: Path) -> None:
    path = tmp_path / "journal.sqlite3"
    h = Harness(path)
    h.to_awaiting()
    before = h.journal.events()
    h.journal.close()
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            "DROP TABLE permits; DROP TABLE effects; DROP TABLE changes; DROP INDEX events_of_task;"
            "ALTER TABLE events DROP COLUMN workflow_digest;"
            "DELETE FROM meta WHERE key = 'epoch'; PRAGMA user_version = 1;"
        )
    h.open()
    assert h.journal.events()[:-1] == before
    assert h.journal.events()[-1]["event"] == "authority_voided"
    assert h.journal.verify()["tasks"] == 1
    h.journal.close()
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (4,)
        assert connection.execute("SELECT count(*) FROM permits").fetchone() == (0,)
        connection.execute("PRAGMA user_version = 5")
    refused("conflict", Journal, path)


# Rehearsals ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["bug-repair", "documentation", "dependency-upgrade"])
def test_a_rehearsal_stops_at_the_human_decision(tmp_path: Path, name: str) -> None:
    node_or_skip()
    cases = load(REHEARSAL)
    case = next(c for c in cases.cases if c.case_id == name)
    base = make_product(REHEARSAL, tmp_path / "product")
    # The invented product's own tests are trusted, so this also runs where namespaces are not available.
    report = rehearse(case, cases.repo, tmp_path / "product", base, tmp_path, Sandbox(require_isolation=False))
    revised = name == "bug-repair"
    assert report["stopped_at_the_human_decision"] is True
    assert (report["state"], report["integration"]) == ("awaiting_human", "mock")
    assert (report["attempts"], report["failed_checks_seen"]) == ((2, 1) if revised else (1, 0))
    assert [pull["draft"] for pull in report["pull_requests"]] == [True]
    assert report["forge_effects"] == {
        "create_branch": 1, "commit": 1 + revised, "open_draft": 1, **({"comment": 1} if revised else {})
    }  # fmt: skip
    assert (report["main_unchanged"], report["independent_approvals"]) == (True, 0)


@pytest.mark.parametrize("name", ["last-page", "tenant-in-the-key", "hidden-gap", "entries-in-order", "day-in-utc"])
def test_a_plausible_repair_of_each_family_is_caught_and_revised(tmp_path: Path, name: str) -> None:
    node_or_skip()
    cases = load(FAMILIES)
    assert {case.case_id for case in cases.cases} == {
        "last-page", "tenant-in-the-key", "hidden-gap", "entries-in-order", "day-in-utc"
    }  # fmt: skip
    case = next(c for c in cases.cases if c.case_id == name)
    base = make_product(FAMILIES, tmp_path / "product")
    report = rehearse(case, cases.repo, tmp_path / "product", base, tmp_path, Sandbox(require_isolation=False))
    assert (report["stopped_at_the_human_decision"], report["integration"]) == (True, "mock")
    assert (report["attempts"], report["failed_checks_seen"], len(report["pull_requests"])) == (2, 1, 1)
    assert (report["main_unchanged"], report["independent_approvals"]) == (True, 0)


@pytest.mark.parametrize("name", ["unseen-test", "two-writers", "figure-without-source", "data-leaves"])
def test_specialists_work_together_and_none_passes_its_own_work(tmp_path: Path, name: str) -> None:
    node_or_skip()
    cases = load_team(TEAM)
    case = next(c for c in cases.cases if c.case_id == name)
    base = make_product(TEAM, tmp_path / "product")
    report = rehearse_team(case, cases.repo, tmp_path / "product", base, tmp_path, Sandbox(require_isolation=False))
    assert (report["ended_as_planned"], report["integration"], report["main_unchanged"]) == (True, "mock", True)
    assert all(pull["draft"] for pull in report["pull_requests"])
    for part in report["parts"]:
        assert len(part["team"]) >= 3
        assert "refused: one agent as writer and reviewer (self_review)" in part["log"]
        assert "refused: an opinion on the writer's own work (not_a_reviewer)" in part["log"]
    objections = [line for part in report["parts"] for line in part["log"] if ": objection" in line]
    assert (
        objections
        == {
            "unseen-test": ["attempt 1: qa-testing: objection ['check_failed']"],
            "two-writers": [],
            "figure-without-source": ["attempt 1: quantitative-research: objection ['figure_without_source']"],
            "data-leaves": ["attempt 1: security-review: objection ['environment_read', 'network_call']"],
        }[name]
    )


def test_a_missing_case_folder_is_a_refusal_and_not_a_crash(tmp_path: Path) -> None:
    with pytest.raises(GefiModelError) as refused:
        load(tmp_path / "absent")
    assert refused.value.code == "not_found"
