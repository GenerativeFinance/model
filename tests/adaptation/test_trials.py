"""Bounded trials with a way back (issues #26 and #47). Every number is invented."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from adaptation.test_portfolio import STATE, approve, experiment, paired
from knowledge_support import FAR, NOW, PAST, POLICY, H, refuses

from gefi_model.adaptation.contracts import Comparison, ExperimentPlan, PairedResult, TaskRef
from gefi_model.adaptation.improvement import Change, ImprovementExperiment, State, rollback_manifest
from gefi_model.adaptation.trials import Ceiling, CeilingApproval, TrialBook, not_ready
from gefi_model.contracts.common import Integration, Principal, ResourceBudget
from gefi_model.knowledge.policy import Refused

FINE: dict[str, list[str]] = {"l1": []}
CEILING = Ceiling(runs=60, cost_microusd=600, model_tokens=6000)
BUDGET = ResourceBudget(
    wall_seconds=1, cpu_seconds=1, memory_mb=1, disk_mb=0, max_processes=1, output_bytes=0, tool_calls=0,
    model_tokens=100, max_attempts=1, cost_microusd=10,
)  # fmt: skip


def planned(state: State = STATE, wave: str = "a", **over: Any) -> tuple[ImprovementExperiment, ExperimentPlan]:
    """An experiment and the plan that it refers to: 10 tasks, 3 seeds, 2 arms."""
    of_plan = {k: over.pop(k) for k in list(over) if k in ExperimentPlan.model_fields and k != "integration"}
    draft = experiment(**over)
    way_back = rollback_manifest(draft, {**STATE, draft.changes[0].component: draft.changes[0].before} | dict(state))
    fields: dict[str, Any] = {
        "plan_id": f"plan-{wave}", "owner": "writer", "evaluator": "outsider",
        "comparisons": (Comparison(name="main", control=way_back.state_before, candidate=way_back.state_after),),
        "tasks": tuple(
            TaskRef(task_digest=H(f"{wave}{n}"), family=f"f{n}", slice="s", protected=n == 0) for n in range(10)
        ),
        "seeds": (0, 1, 2), "wave": 1, "max_waves": 1, "minimum_gain_bps": 500, "alpha_bps": 500,
        "budget_per_run": BUDGET, "threshold_approval": H("owner"), "integration": Integration.INTEGRATED,
        "registered_at": PAST,
    }  # fmt: skip
    plan = ExperimentPlan(**{**fields, **of_plan})
    return experiment(**{**over, "plan_digest": plan.digest()}), plan


def allow(test: ImprovementExperiment, ceiling: Ceiling = CEILING, **over: Any) -> CeilingApproval:
    fields: dict[str, Any] = {
        "approver": Principal(kind="human", id="reviewer"), "experiment_digest": test.digest(),
        "ceiling_digest": ceiling.digest(), "record_digest": H("mail"), "expires_at": FAR, **over,
    }  # fmt: skip
    return CeilingApproval(**fields)


def reasons(test: ImprovementExperiment, plan: ExperimentPlan, **over: Any) -> tuple[str, ...]:
    given = {"state": STATE, "ceiling": CEILING, "lesson_problems": FINE, "tasks_used": (), "now": NOW, **over}
    ceiling = given.pop("ceiling")
    approval = given.pop("approval", allow(test, ceiling))
    return not_ready(test, plan, given.pop("state"), (), ceiling, approval, POLICY, **given)


def good(test: ImprovementExperiment, state: State = STATE) -> PairedResult:
    back = rollback_manifest(test, state)
    return paired(back.state_before, back.state_after, plan_digest=test.plan_digest)


def begin(book: TrialBook, test: ImprovementExperiment, plan: ExperimentPlan, state: State = STATE) -> dict[str, str]:
    return book.begin(test, plan, state, CEILING, allow(test), POLICY, actor="ann", lesson_problems=FINE)


def keep(book: TrialBook, test: ImprovementExperiment, state: State = STATE) -> dict[str, str]:
    result = good(test, state)
    outcome, after = book.end(result, approve(result), POLICY, actor="ann", lesson_problems=FINE)
    assert outcome.decision == "keep", outcome.reasons
    return after


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"evaluator": "Writer", "owner": "someone"}, "evaluation_not_independent"),
        ({"threshold_approval": None}, "thresholds_not_approved"),
        ({"alpha_bps": 1}, "too_few_families"),
        ({"registered_at": NOW}, "plan_not_first"),
        ({"comparisons": (Comparison(name="m", control=H("a"), candidate=H("b")),)}, "comparison_not_registered"),
        ({"budget_per_run": BUDGET.model_copy(update={"max_attempts": 2})}, "trial_too_large"),
        ({"budget_per_run": BUDGET.model_copy(update={"cost_microusd": 11})}, "trial_too_large"),
        ({"budget_per_run": BUDGET.model_copy(update={"model_tokens": 101})}, "trial_too_large"),
        ({"integration": Integration.MOCK}, "mock_and_real_mixed"),
    ],
)
def test_a_trial_that_cannot_be_measured_or_afforded_does_not_start(over: dict[str, Any], code: str) -> None:
    assert reasons(*planned()) == ()
    own = {k: v for k, v in over.items() if k != "integration"}
    # An experiment's own date is part of it, so only the plan is late here.
    test, plan = planned(**{k: v for k, v in own.items() if k != "registered_at"})
    if late := {k: v for k, v in over.items() if k in ("registered_at", "integration")}:
        plan = plan.model_copy(update=late)
        test = experiment(plan_digest=plan.digest())
    assert reasons(test, plan) == (code,)


def test_what_changed_since_the_plan_stops_it_too() -> None:
    test, plan = planned()
    assert reasons(test, plan, approval=None) == ("ceiling_not_approved",)
    assert reasons(test, plan, ceiling=replace(CEILING, runs=59)) == ("trial_too_large",)
    assert reasons(test, plan, lesson_problems={}) == ("lesson_not_usable",)
    assert reasons(test, plan, tasks_used=[H("a3")]) == ("tasks_used_before",)
    assert reasons(test, plan, state={**STATE, "prompt": H("p9")}) == ("component_changed_meanwhile",)
    assert reasons(test, plan, state={**STATE, "retry_policy": H("r9")}) == ("comparison_not_registered",)
    assert reasons(experiment(), plan) == ("plan_of_other_experiment",)


def test_an_unfinished_trial_is_found_and_undone_after_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "trials.db"
    test, plan = planned()
    with TrialBook(path, clock=lambda: NOW) as book:
        assert begin(book, test, plan)["prompt"] == H("p2")
    with TrialBook(path, clock=lambda: NOW) as book:
        left = book.running()
        assert left is not None
        assert (left.experiment, left.before) == (test, STATE)
        refuses("trial_already_running", begin, book, *planned(wave="b", experiment_id="e2"))
        outcome, state = book.end(None, None, POLICY, actor="ann", lesson_problems=FINE)
        assert (outcome.decision, state) == ("roll_back", STATE)
        refuses("no_trial_running", book.end, None, None, POLICY, actor="ann", lesson_problems=FINE)
        book.verify_audit()


def test_a_crash_while_ending_leaves_the_trial_running(monkeypatch: pytest.MonkeyPatch) -> None:
    book = TrialBook(":memory:", clock=lambda: NOW)
    test, plan = planned()
    begin(book, test, plan)

    def fail(*_: Any, **__: Any) -> str:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(book, "_audit", fail)
        with pytest.raises(OSError, match="disk full"):
            book.end(None, None, POLICY, actor="ann", lesson_problems=FINE)
    assert book.running() is not None
    assert book.state() is None
    assert keep(book, test)["prompt"] == H("p2")


def test_the_same_rejected_change_does_not_start_again() -> None:
    book = TrialBook(":memory:", clock=lambda: NOW)
    test, plan = planned()
    begin(book, test, plan)
    book.end(None, None, POLICY, actor="ann", lesson_problems=FINE)
    for wave, why in (("a", "tasks_used_before,rejected_before"), ("b", "rejected_before")):
        with pytest.raises(Refused) as error:
            begin(book, *planned(wave=wave, experiment_id="e2"))
        assert (error.value.code, error.value.detail["because"]) == ("trial_not_ready", why)
    refuses("state_not_from_this_book", begin, book, *planned(wave="b"), {**STATE, "retry_policy": H("r2")})


def test_a_kept_change_falls_with_its_lesson_and_the_newest_goes_first() -> None:
    book = TrialBook(":memory:", clock=lambda: NOW)
    first, plan = planned()
    begin(book, first, plan)
    one = keep(book, first)
    second, plan = planned(
        one, "b", experiment_id="e2", error_family="f2", remedy="add_retry_or_check", lessons=("l2",),
        changes=(Change(component="retry_policy", before=H("r1"), after=H("r2")),),
    )  # fmt: skip
    both: dict[str, list[str]] = {"l1": [], "l2": []}
    book.begin(second, plan, one, CEILING, allow(second), POLICY, actor="ann", lesson_problems=both)
    result = good(second, one)
    _, two = book.end(result, approve(result), POLICY, actor="ann", lesson_problems=both)
    assert two == book.state() == {"prompt": H("p2"), "retry_policy": H("r2")}

    assert book.lost(both) == []
    assert book.lost({"l1": ["lesson_withdrawn"], "l2": []}) == ["e1"]
    assert book.lost({}) == ["e1", "e2"]
    refuses("reason_invalid", book.undo_newest, actor="ann", reason="because of this")
    assert book.undo_newest(actor="ann", reason="lesson_withdrawn") == one
    assert book.undo_newest(actor="ann", reason="lesson_withdrawn") == STATE == book.state()
    refuses("nothing_to_undo", book.undo_newest, actor="ann", reason="lesson_withdrawn")
    assert [outcome.decision for _, outcome in book.past()] == ["roll_back"] * 2
    with pytest.raises(Refused) as error:
        begin(book, *planned(wave="c", experiment_id="e3"))
    assert error.value.detail["because"] == "rejected_before"


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"approver": Principal(kind="human", id="writer")}, "ceiling_approval_needs_a_reviewer"),
        ({"approver": Principal(kind="agent", id="reviewer")}, "ceiling_approval_needs_a_reviewer"),
        ({"expires_at": NOW}, "ceiling_approval_expired"),
        ({"experiment_digest": H("another")}, "ceiling_approval_for_something_else"),
        ({"ceiling_digest": replace(CEILING, runs=61).digest()}, "ceiling_approval_for_something_else"),
    ],
)
def test_an_approval_of_the_ceiling_is_checked(over: dict[str, Any], code: str) -> None:
    test, plan = planned()
    assert code in reasons(test, plan, approval=allow(test, **over))


def test_the_author_cannot_approve_their_own_ceiling() -> None:
    test, plan = planned()
    test = test.model_copy(update={"author": "Reviewer"})
    assert reasons(test, plan) == ("ceiling_approval_by_author",)


def test_one_approval_starts_one_trial() -> None:
    book = TrialBook(":memory:", clock=lambda: NOW)
    test, plan = planned()
    begin(book, test, plan)
    book.end(None, None, POLICY, actor="ann", lesson_problems=FINE)
    other, plan = planned(wave="b", experiment_id="e2", error_family="f2")
    with pytest.raises(Refused) as error:
        book.begin(other, plan, STATE, CEILING, allow(test), POLICY, actor="ann", lesson_problems=FINE)
    assert "ceiling_approval_for_something_else" in str(error.value.detail["because"])


@pytest.mark.parametrize(("tokens", "decision"), [(3_000, "keep"), (3_001, "roll_back"), (10**9, "roll_back")])
def test_a_trial_that_used_more_than_its_ceiling_is_undone(tmp_path: Path, tokens: int, decision: str) -> None:
    """The ceiling is stored with the trial, so it also holds after a restart."""
    test, plan = planned()
    with TrialBook(tmp_path / "trials.db", clock=lambda: NOW) as book:
        begin(book, test, plan)
    with TrialBook(tmp_path / "trials.db", clock=lambda: NOW) as book:
        result = good(test).model_copy(update={"control_tokens": 3_000, "candidate_tokens": tokens})
        outcome, state = book.end(result, approve(result), POLICY, actor="ann", lesson_problems=FINE)
    assert outcome.decision == decision
    assert outcome.reasons == (() if decision == "keep" else ("ceiling_exceeded",))
    assert state["prompt"] == (H("p2") if decision == "keep" else H("p1"))


@pytest.mark.parametrize("table", ["trials", "endings", "undone", "states"])
def test_a_book_notices_what_was_written_around_it(tmp_path: Path, table: str) -> None:
    path = tmp_path / "trials.db"
    with TrialBook(path, clock=lambda: NOW) as book:
        test, plan = planned()
        begin(book, test, plan)
        keep(book, test)
        book.undo_newest(actor="ann", reason="lesson_withdrawn")
        column = [c["name"] for c in book.db.execute(f"PRAGMA table_info({table})")][-1]
        for change in (
            f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}",  # noqa: S608 - fixed names
            f"DELETE FROM {table}",  # noqa: S608 - fixed names
            f"UPDATE {table} SET {column} = '{{}}'",  # noqa: S608 - fixed names
        ):
            with pytest.raises(sqlite3.IntegrityError):
                book.db.execute(change)
    with sqlite3.connect(path) as raw:
        for name in raw.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE '%no_update'"):
            raw.execute(f"DROP TRIGGER {name[0]}")
        raw.execute(f"UPDATE {table} SET {column} = '{{}}'")  # noqa: S608 - fixed names
    raw.close()
    refuses("rows_differ_from_audit", TrialBook, path)
