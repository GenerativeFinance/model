"""Improvement proposals that rest on admitted lessons and a residual analysis (issues #26 and #47).

A proposal is a question for a person. It names its evidence, what was already tried and rejected, and which regression
tests must stay green. It changes nothing, and it falls with any lesson that it rests on.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, ClassVar, Literal

from pydantic import Field

from gefi_model.adaptation.contracts import Remedy, ResidualFamily
from gefi_model.adaptation.improvement import FITS, Past
from gefi_model.contracts.common import (
    Contract,
    Digest,
    Identifier,
    Integration,
    Model,
    Positive,
    RepoPath,
    Timestamp,
)
from gefi_model.experience.library import ExperienceLibrary
from gefi_model.knowledge.policy import Refused, require


class Support(Model):
    lesson_id: Identifier
    lesson_sha256: Digest
    receipt_sha256: Digest
    regression_test: RepoPath
    regression_state: Literal["not_run", "passed", "failed", "unstable"]


class ImprovementProposal(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.improvement-proposal.v1"
    contract: Literal["gefi.model.improvement-proposal.v1"] = "gefi.model.improvement-proposal.v1"

    proposal_id: Identifier
    author: Identifier
    error_family: Identifier
    remedy: Remedy
    residual_plan_digest: Digest
    failures: Positive = Field(description="Tasks of this family that still fail.")
    support: Annotated[tuple[Support, ...], Field(min_length=2, max_length=64)]
    rejected_before: tuple[Identifier, ...] = Field(description="Experiments with the same remedy that were undone.")
    integration: Integration
    proposed_at: Timestamp
    execution_authorized: Literal[False] = False
    training_use: Literal[False] = False


def propose(
    library: ExperienceLibrary,
    residual: ResidualFamily,
    lesson_ids: Iterable[str],
    past: Iterable[Past],
    *,
    proposal_id: str,
    author: str,
) -> ImprovementProposal:
    """Refuses a remedy that nobody measured, one incident told twice, and a lesson that may not be used now."""
    library.policy.check("producers", author)
    if residual.remedy == "consider_adaptation":
        raise Refused("training_disabled")
    evidence = {
        "improve_prompt": residual.fixed_by_prompt,
        "improve_retrieval": residual.fixed_by_context,
        "add_retry_or_check": residual.unstable,
    }
    require(
        residual.remedy in FITS and evidence.get(residual.remedy) and not (residual.unavailable or residual.unmeasured),
        "remedy_not_measured",
    )
    names = sorted(set(lesson_ids))
    lessons = [library.lesson(name) for name in names]
    links = library.regressions()
    require(len({lesson.family for lesson in lessons}) > 1, "incident_not_recurring")
    for name in names:
        state = links.get(name, {}).get("state")
        require(state not in ("failed", "unstable"), f"regression_{state}")
        # Two lessons about one change are one observation, even when a reviewer admitted both.
        twins = {n for n, why in library.similar(name).items() if n in names and "same_change" in why}
        require(not twins, "support_counted_twice")
    support = tuple(
        Support(
            lesson_id=lesson.lesson_id,
            lesson_sha256=lesson.digest(),
            receipt_sha256=lesson.receipt_digest,
            regression_test=lesson.regression_test,
            regression_state=links[lesson.lesson_id]["state"],
        )
        for lesson in lessons
    )
    real = all(lesson.integration is Integration.INTEGRATED for lesson in lessons)
    made = ImprovementProposal(
        proposal_id=proposal_id,
        author=author,
        error_family=residual.family,
        remedy=residual.remedy,
        residual_plan_digest=residual.plan_digest,
        failures=residual.failures,
        support=support,
        rejected_before=tuple(
            sorted(
                old.experiment_id
                for old, outcome in past
                if outcome.decision == "roll_back"
                and outcome.experiment_digest == old.digest()
                and (old.error_family, old.remedy) == (residual.family, residual.remedy)
            )
        ),
        integration=Integration.INTEGRATED if real else Integration.MOCK,
        proposed_at=library.now,
    )
    library.research.register_derivative(
        made.digest(), kind="document", use="rag", parents=[f"lesson:{name}" for name in names], actor=author
    )
    return made


def problems(proposal: ImprovementProposal, library: ExperienceLibrary) -> list[str]:
    """Why the proposal may not be considered now."""
    found = library.research.node_problems(f"document:{proposal.digest()}")
    links = library.regressions()
    for item in proposal.support:
        state = links.get(item.lesson_id, {}).get("state")
        if state in ("failed", "unstable"):
            found.append(f"regression_{state}")
    return list(dict.fromkeys(found))
