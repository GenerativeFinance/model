"""Trials of one change at a time, with a way back that survives a restart (issues #26 and #47).

A trial starts only when it can be measured, afforded and undone. The state before it is written down first. A trial
that nobody finished ends as a rollback. The book says which state should be in use; it installs nothing.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from gefi_model.adaptation.contracts import ExperimentPlan, PairedResult
from gefi_model.adaptation.improvement import (
    ImprovementExperiment,
    ImprovementOutcome,
    Past,
    RollbackManifest,
    State,
    conclude,
    roll_back,
    rollback_manifest,
    tried_before,
    try_out,
)
from gefi_model.adaptation.routes import Approval
from gefi_model.adaptation.study import can_reach_significance
from gefi_model.canonical import canonical_bytes, digest
from gefi_model.knowledge.policy import AdmissionPolicy, Refused, identifier, require, same
from gefi_model.knowledge.storage import Store

SCHEMA = """
CREATE TABLE trials (
  number INTEGER PRIMARY KEY, experiment_id TEXT NOT NULL UNIQUE, experiment TEXT NOT NULL, way_back TEXT NOT NULL,
  before TEXT NOT NULL, tasks TEXT NOT NULL, started_at TEXT NOT NULL
) STRICT;
CREATE TABLE endings (
  number INTEGER PRIMARY KEY REFERENCES trials, outcome TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
CREATE TABLE undone (
  number INTEGER PRIMARY KEY REFERENCES endings, reason TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
CREATE TABLE states (seq INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT NOT NULL) STRICT;
"""


@dataclass(frozen=True)
class Ceiling:
    """What the owner allows one trial to use at most, both arms together."""

    approval: str | None
    runs: int
    cost_microusd: int
    model_tokens: int


@dataclass(frozen=True)
class Trial:
    number: int
    experiment: ImprovementExperiment
    way_back: RollbackManifest
    before: dict[str, str]


def not_ready(
    experiment: ImprovementExperiment,
    plan: ExperimentPlan,
    state: State,
    past: Iterable[Past],
    ceiling: Ceiling,
    *,
    lesson_problems: Mapping[str, Iterable[Any]],
    tasks_used: Iterable[str],
    now: str,
) -> tuple[str, ...]:
    """Every reason why the trial may not start. Each can be checked before anything is spent."""
    found = []
    if plan.digest() != experiment.plan_digest:
        found.append("plan_of_other_experiment")
    if plan.integration is not experiment.integration:
        found.append("mock_and_real_mixed")
    if not plan.registered_at <= experiment.registered_at <= now:
        found.append("plan_not_first")
    if same(plan.evaluator, experiment.author):
        found.append("evaluation_not_independent")
    if plan.threshold_approval is None:
        found.append("thresholds_not_approved")
    if not can_reach_significance(plan):
        found.append("too_few_families")
    if not {t.task_digest for t in plan.tasks}.isdisjoint(tasks_used):
        found.append("tasks_used_before")
    try:
        way_back = rollback_manifest(experiment, state)
    except Refused as error:
        found.append(error.code)
    else:
        if (way_back.state_before, way_back.state_after) not in {(c.control, c.candidate) for c in plan.comparisons}:
            found.append("comparison_not_registered")
    if tried_before(experiment, past):
        found.append("rejected_before")
    if any(list(lesson_problems.get(lesson, ["not_checked"])) for lesson in experiment.lessons):
        found.append("lesson_not_usable")
    arms = {arm for c in plan.comparisons for arm in (c.control, c.candidate)}
    runs, each = len(arms) * len(plan.tasks) * len(plan.seeds), plan.budget_per_run
    if ceiling.approval is None:
        found.append("ceiling_not_approved")
    # A run may be tried again as often as its budget says, and every try costs.
    tries = runs * each.max_attempts
    if (
        tries > ceiling.runs
        or tries * each.cost_microusd > ceiling.cost_microusd
        or tries * each.model_tokens > ceiling.model_tokens
    ):
        found.append("trial_too_large")
    return tuple(found)


class TrialBook(Store):
    system = "trials"
    migrations = (SCHEMA,)

    def begin(
        self,
        experiment: ImprovementExperiment,
        plan: ExperimentPlan,
        state: State,
        ceiling: Ceiling,
        *,
        actor: str,
        lesson_problems: Mapping[str, Iterable[Any]],
    ) -> dict[str, str]:
        """The state for the trial. The way back is stored before this returns. One trial runs at a time."""
        with self.transaction():
            require(self.running() is None, "trial_already_running")
            expected = self.state()
            require(expected is None or expected == dict(state), "state_not_from_this_book")
            reasons = not_ready(
                experiment,
                plan,
                state,
                self.past(),
                ceiling,
                lesson_problems=lesson_problems,
                tasks_used=self._tasks(),
                now=self.now,
            )
            if reasons:
                raise Refused("trial_not_ready", because=",".join(reasons))
            known = self.row("SELECT 1 FROM trials WHERE experiment_id = ?", experiment.experiment_id)
            require(known is None, "trial_repeated")
            way_back = rollback_manifest(experiment, state)
            after = try_out(experiment, state, way_back)
            number = self.row("SELECT COALESCE(MAX(number), 0) + 1 AS n FROM trials")["n"]
            stored = (
                experiment.canonical().decode(),
                way_back.canonical().decode(),
                canonical_bytes(dict(state)).decode(),
                canonical_bytes(sorted(t.task_digest for t in plan.tasks)).decode(),
            )
            row = (number, experiment.experiment_id, *stored, self.now)
            self.db.execute("INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?)", row)
            self._audit(actor, "trial_started", str(number), {"experiment": experiment.digest()})
        return after

    def running(self) -> Trial | None:
        """The trial without an ending. After a restart this is what to finish or to undo."""
        row = self.row("SELECT * FROM trials WHERE number NOT IN (SELECT number FROM endings)")
        return None if row is None else self._trial(row)

    def end(
        self,
        result: PairedResult | None,
        approval: Approval | None,
        policy: AdmissionPolicy,
        *,
        actor: str,
        lesson_problems: Mapping[str, Iterable[Any]],
    ) -> tuple[ImprovementOutcome, dict[str, str]]:
        """Keep or undo the running trial. Without a result it is undone. Returns the state to use."""
        with self.transaction():
            trial = self.running()
            if trial is None:
                raise Refused("no_trial_running")
            outcome = conclude(
                trial.experiment,
                trial.way_back,
                result,
                approval,
                policy,
                lesson_problems=lesson_problems,
                now=self.now,
            )
            state = try_out(trial.experiment, trial.before, trial.way_back)
            if outcome.decision == "roll_back":
                state = roll_back(trial.way_back, state)
            row = (trial.number, outcome.canonical().decode(), self.now)
            self.db.execute("INSERT INTO endings VALUES (?, ?, ?)", row)
            self._now_in_use(state)
            self._audit(actor, f"trial_{outcome.decision}", str(trial.number), {"outcome": outcome.digest()})
        return outcome, state

    def undo_newest(self, *, actor: str, reason: str) -> dict[str, str]:
        """Take back the newest change that is still kept, for example because its lesson was withdrawn."""
        identifier(reason, "reason_invalid")
        with self.transaction():
            require(self.running() is None, "trial_already_running")
            kept = self._kept()
            require(kept, "nothing_to_undo")
            trial, state = kept[-1], self.state()
            restored = roll_back(trial.way_back, state or {})
            self.db.execute("INSERT INTO undone VALUES (?, ?, ?)", (trial.number, reason, self.now))
            self._now_in_use(restored)
            self._audit(actor, "change_undone", str(trial.number), {"reason": reason})
        return restored

    def lost(self, lesson_problems: Mapping[str, Iterable[Any]]) -> list[str]:
        """Kept changes that rest on a lesson that may no longer be used. They stay listed until they are undone."""
        return [
            trial.experiment.experiment_id
            for trial in self._kept()
            if any(list(lesson_problems.get(lesson, ["not_checked"])) for lesson in trial.experiment.lessons)
        ]

    def state(self) -> dict[str, str] | None:
        """The state that should be in use. During a trial this is the state before it. None in an empty book."""
        row = self.row("SELECT state FROM states ORDER BY seq DESC LIMIT 1")
        return None if row is None else dict(json.loads(row["state"]))

    def _now_in_use(self, state: State) -> None:
        self.db.execute("INSERT INTO states (state) VALUES (?)", (canonical_bytes(dict(state)).decode(),))

    def past(self) -> list[Past]:
        """Every ended trial. One that was undone later counts as rejected, so it does not come back unread."""
        rows = self.db.execute(
            "SELECT t.*, e.outcome, u.reason FROM trials t JOIN endings e USING (number) "
            "LEFT JOIN undone u USING (number) ORDER BY t.number"
        ).fetchall()
        found = []
        for row in rows:
            outcome = ImprovementOutcome.model_validate_json(row["outcome"])
            if row["reason"]:
                update = {"decision": "roll_back", "reasons": (*outcome.reasons, row["reason"])}
                outcome = outcome.model_copy(update=update)
            found.append((self._trial(row).experiment, outcome))
        return found

    def _kept(self) -> list[Trial]:
        rows = self.db.execute(
            "SELECT t.*, e.outcome FROM trials t JOIN endings e USING (number) "
            "WHERE number NOT IN (SELECT number FROM undone) ORDER BY number"
        ).fetchall()
        return [self._trial(row) for row in rows if json.loads(row["outcome"])["decision"] == "keep"]

    def _tasks(self) -> set[str]:
        return {task for row in self.db.execute("SELECT tasks FROM trials") for task in json.loads(row["tasks"])}

    @staticmethod
    def _trial(row: Any) -> Trial:
        experiment = ImprovementExperiment.model_validate_json(row["experiment"])
        way_back, before = RollbackManifest.model_validate_json(row["way_back"]), dict(json.loads(row["before"]))
        require(way_back.experiment_digest == experiment.digest(), "rollback_for_other_experiment")
        require(way_back.state_before == digest(before), "rollback_does_not_fit")
        return Trial(int(row["number"]), experiment, way_back, before)
