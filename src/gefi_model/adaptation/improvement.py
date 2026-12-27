"""Small, reversible improvements that change no weights, and what became of each (issues #26 and #47).

An experiment names every component that it changes with the digest before and after, so its way back is known before it
starts. It is kept only for a proven gain and a person's approval. A rejected one is kept too: as a warning and as a
negative case for evaluation, never as training data.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.adaptation.contracts import PairedResult, Remedy
from gefi_model.adaptation.routes import Approval
from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Code,
    Contract,
    Digest,
    Identifier,
    Integration,
    Model,
    ShortText,
    Timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.knowledge.policy import AdmissionPolicy, require

TRAINING_ENABLED = False
"""Turning this on needs the rights and evidence that `gate.decide` lists, and separate approval. No code reads a
setting for it."""

Component = Literal["prompt", "retrieval_settings", "knowledge", "repository_index", "retry_policy", "tool_grants"]
FITS: Mapping[Remedy, frozenset[str]] = {
    "improve_prompt": frozenset({"prompt"}),
    "improve_retrieval": frozenset({"retrieval_settings", "knowledge", "repository_index"}),
    "add_retry_or_check": frozenset({"retry_policy"}),
}
State = Mapping[str, str]
"""Digest of each component now in use."""


class Change(Model):
    component: Component
    before: Digest
    after: Digest

    @model_validator(mode="after")
    def _differs(self) -> Self:
        if self.before == self.after:
            raise inconsistent("a change changes something")
        return self


class ImprovementExperiment(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.improvement-experiment.v1"
    contract: Literal["gefi.model.improvement-experiment.v1"] = "gefi.model.improvement-experiment.v1"

    experiment_id: Identifier
    author: Identifier
    error_family: Identifier
    remedy: Remedy = Field(description="From the residual analysis of this family.")
    hypothesis: ShortText
    lessons: Annotated[tuple[Identifier, ...], Field(max_length=64)] = ()
    plan_digest: Digest
    changes: Annotated[tuple[Change, ...], Field(min_length=1, max_length=1)] = Field(
        description="One at a time, because two changes at once explain nothing."
    )
    integration: Integration
    registered_at: Timestamp

    @model_validator(mode="after")
    def _fits(self) -> Self:
        require_unique(self.lessons, "lesson")
        if self.remedy not in FITS or any(c.component not in FITS[self.remedy] for c in self.changes):
            raise inconsistent("the change does not follow from the residual analysis")
        return self


class RollbackManifest(Contract):
    """Made before the change. It restores exact digests, and only from the state that the experiment left."""

    CONTRACT: ClassVar[str] = "gefi.model.rollback-manifest.v1"
    contract: Literal["gefi.model.rollback-manifest.v1"] = "gefi.model.rollback-manifest.v1"

    experiment_digest: Digest
    restore: Annotated[tuple[Change, ...], Field(min_length=1)]
    state_before: Digest
    state_after: Digest
    integration: Integration


def rollback_manifest(experiment: ImprovementExperiment, state: State) -> RollbackManifest:
    changed = dict(state) | {str(c.component): c.after for c in experiment.changes}
    for change in experiment.changes:
        require(state.get(change.component) == change.before, "component_changed_meanwhile")
    return RollbackManifest(
        experiment_digest=experiment.digest(),
        restore=tuple(Change(component=c.component, before=c.after, after=c.before) for c in experiment.changes),
        state_before=digest(dict(state)),
        state_after=digest(changed),
        integration=experiment.integration,
    )


def try_out(experiment: ImprovementExperiment, state: State, way_back: RollbackManifest) -> dict[str, str]:
    """The state for a trial. It needs the matching way back first, and it changes nothing that is in use."""
    require(way_back.experiment_digest == experiment.digest(), "rollback_for_other_experiment")
    require(way_back == rollback_manifest(experiment, state), "rollback_does_not_fit")
    return dict(state) | {str(c.component): c.after for c in experiment.changes}


def roll_back(way_back: RollbackManifest, state: State) -> dict[str, str]:
    """Restore the state before. Anything else that changed since is not overwritten: a person looks first."""
    require(digest(dict(state)) == way_back.state_after, "state_changed_since")
    restored = dict(state) | {str(c.component): c.after for c in way_back.restore}
    require(digest(restored) == way_back.state_before, "rollback_incomplete")
    return restored


class ImprovementOutcome(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.improvement-outcome.v1"
    contract: Literal["gefi.model.improvement-outcome.v1"] = "gefi.model.improvement-outcome.v1"

    experiment_digest: Digest
    decision: Literal["keep", "roll_back"]
    reasons: tuple[Code, ...]
    result_digest: Digest | None
    rollback_digest: Digest
    training_use: Literal[False] = False
    integration: Integration
    decided_at: Timestamp


Past = tuple[ImprovementExperiment, ImprovementOutcome]


def conclude(
    experiment: ImprovementExperiment,
    way_back: RollbackManifest,
    result: PairedResult | None,
    approval: Approval | None,
    policy: AdmissionPolicy,
    *,
    lesson_problems: Mapping[str, Iterable[Any]],
    now: str,
    trial_problems: Iterable[str] = (),
) -> ImprovementOutcome:
    """Keep only a proven, approved gain. Every other end is a rollback, and a missing result is one of them.

    `trial_problems` is what went wrong while the trial ran, for example that it used more than it was allowed.
    """
    require(way_back.experiment_digest == experiment.digest(), "rollback_for_other_experiment")
    reasons = list(trial_problems)
    if result is None:
        reasons.append("not_measured")
    else:
        if result.plan_digest != experiment.plan_digest:
            reasons.append("result_of_other_plan")
        if (result.control, result.candidate) != (way_back.state_before, way_back.state_after):
            reasons.append("result_for_other_state")
        if result.integration is not experiment.integration:
            reasons.append("mock_and_real_mixed")
        elif result.integration is not Integration.INTEGRATED:
            reasons.append("evidence_is_mock")
        if result.disposition != "useful":
            reasons.append(f"result_{result.disposition}")
    for lesson in experiment.lessons:
        # A lesson that was not looked up counts as lost.
        if list(lesson_problems.get(lesson, ["not_checked"])):
            reasons.append("lesson_not_usable")
    if approval is None:
        reasons.append("not_approved")
    elif result is not None:
        named = (approval.manifest_digest, approval.result_digest)
        if named != (way_back.state_after, digest(result.to_wire())):
            reasons.append("approval_for_something_else")
        if approval.approver.kind != "human" or approval.approver.id not in policy.reviewers:
            reasons.append("approval_needs_a_reviewer")
        if approval.approver.id.casefold() == experiment.author.casefold():
            reasons.append("approval_by_author")
        if approval.expires_at <= now:
            reasons.append("approval_expired")
    return ImprovementOutcome(
        experiment_digest=experiment.digest(),
        decision="roll_back" if reasons else "keep",
        reasons=tuple(dict.fromkeys(reasons)),
        result_digest=digest(result.to_wire()) if result else None,
        rollback_digest=way_back.digest(),
        integration=experiment.integration,
        decided_at=now,
    )


def tried_before(
    experiment: ImprovementExperiment, past: Iterable[tuple[ImprovementExperiment, ImprovementOutcome]]
) -> list[str]:
    """Earlier rejected experiments with the same change for the same family. A person should read them first."""
    return sorted(
        old.experiment_id
        for old, outcome in past
        if outcome.decision == "roll_back"
        and outcome.experiment_digest == old.digest()
        and old.error_family == experiment.error_family
        and {(c.component, c.after) for c in old.changes} & {(c.component, c.after) for c in experiment.changes}
    )


def ledger(past: Iterable[Past]) -> dict[str, Any]:
    """Counts of kept and rejected experiments by reason, so that failures are as visible as gains."""
    items = list(past)
    require(all(o.experiment_digest == e.digest() for e, o in items), "outcome_for_other_experiment")
    return {
        "kept": sum(o.decision == "keep" for _, o in items),
        "rolled_back": sum(o.decision == "roll_back" for _, o in items),
        "reasons": dict(sorted(Counter(r for _, o in items for r in o.reasons).items())),
        "families": dict(sorted(Counter(e.error_family for e, _ in items).items())),
        "mock": sum(e.integration is Integration.MOCK for e, _ in items),
    }
