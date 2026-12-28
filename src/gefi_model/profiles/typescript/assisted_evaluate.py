"""Measure a model-assisted review on cases with known defects. Prepared, and never run with a real model.

A plan names the exact weights, the cases, the person who allowed it and the scorer, before anything runs. The run
refuses a backend that is not the one in the plan. What it returns is a measurement with its reasons for doubt. It is
not a qualification: `connectors/cloudflare/evaluation` and an independent person decide that.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts import (
    Contract,
    DataClass,
    FailureReason,
    Integration,
    ModelIdentity,
    Principal,
    ResourceBudget,
    format_timestamp,
)
from gefi_model.contracts.common import (
    Count,
    Digest,
    Identifier,
    Model,
    ShortText,
    Timestamp,
    inconsistent,
    require_order,
)
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.profiles.typescript.assisted import AssistedReview, Reviewers, review_with_models
from gefi_model.profiles.typescript.evaluate import _LINE_TOLERANCE, _NEARBY, Case, expected_line
from gefi_model.profiles.typescript.replay import Replay
from gefi_model.profiles.typescript.specialist import SourceSet

SYNTHETIC_REPO = "GenerativeFinance/model"
"""Where the cases live. Their commits are made up from their content, so nothing can cite them as real code."""


class EvaluationPlan(Contract):
    """Fixed before the run. Changing one field makes another plan."""

    CONTRACT: ClassVar[str] = "gefi.model.review-evaluation-plan.v1"
    contract: Literal["gefi.model.review-evaluation-plan.v1"] = "gefi.model.review-evaluation-plan.v1"

    plan_id: Identifier
    suite_id: Identifier
    suite_digest: Digest
    cases_exposed: bool = Field(description="True if the author of the pipeline or the model could have seen a case.")
    proposer: ModelIdentity
    challenger: ModelIdentity | None = None
    data_class: DataClass
    budget: ResourceBudget = Field(description="For each case and each model.")
    author: Principal = Field(description="Who made the pipeline and its prompts.")
    evaluator: Principal = Field(description="Who runs and scores it.")
    approved_by: Principal
    approved_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _separate(self) -> Self:
        if self.approved_by.kind != "human":
            raise inconsistent("only a person can approve that a model is run")
        if self.evaluator == self.author:
            raise inconsistent("the author of the pipeline cannot score it")
        require_order(self.approved_at, self.expires_at, "the approval")
        return self


class Tally(Model):
    seeded: Count = 0
    found: Count = Field(default=0, description="Right class and file, within two lines.")
    near: Count = Field(default=0, description="Right file within ten lines, whatever the class.")
    reproduced: Count = Field(default=0, description="Found, and shown by a test that the model wrote.")
    wrongly_refuted: Count = Field(default=0, description="Found, and then refuted by the challenger.")
    false_claims: Count = Field(default=0, description="Any other claim, refuted ones left out.")
    false_claims_refuted: Count = 0
    false_claims_reproduced: Count = Field(default=0, description="The worst kind: wrong, with a test that agrees.")
    corrections: Count = Field(default=0, description="Changes that take a defect out, or have none.")
    quiet_corrections: Count = 0
    refused: Count = Field(default=0, description="Claims without a citation that holds.")


class ReviewEvaluation(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.review-evaluation.v1"
    contract: Literal["gefi.model.review-evaluation.v1"] = "gefi.model.review-evaluation.v1"

    plan_digest: Digest
    suite_digest: Digest
    proposer: ModelIdentity
    challenger: ModelIdentity | None
    tally: Tally
    by_class: dict[str, Tally]
    missed: tuple[ShortText, ...]
    incomplete: tuple[ShortText, ...] = Field(description="Cases in which some part got no usable reply.")
    output_tokens: Count
    integration: Integration
    blockers: Annotated[tuple[FailureReason, ...], Field(min_length=1)] = Field(
        description="Why this qualifies nothing by itself. Never empty."
    )
    measured_at: Timestamp

    @model_validator(mode="after")
    def _mock_says_so(self) -> Self:
        if self.integration is not Integration.INTEGRATED and "not_a_real_model" not in {b.code for b in self.blockers}:
            raise inconsistent("a scripted run must say that no real model took part")
        return self


FOLDER = "case/variant/"
"""Both variants stand here, so that no path tells which one it is."""


def suite_digest(cases: tuple[Case, ...]) -> str:
    """Of all that a model or a test can see, helpers included."""
    parts = [(c, v, f) for c in cases for v, files in (*c.variants.items(), ("support", c.support)) for f in files]
    return digest([[c.case_id, v, f.path, f.text] for c, v, f in parts])


def _sources(case: Case, variant: str) -> SourceSet:
    files = {FOLDER + f.path: f.text for f in case.variants[variant]} | {f.path: f.text for f in case.support}
    made_up = digest([case.case_id, variant, files])[:40]
    content = {path: text.encode() for path, text in files.items()}
    return SourceSet(SYNTHETIC_REPO, made_up, content, "2026-01-01T00:00:00Z", DataClass.PUBLIC)


def _count(into: Tally, **more: int) -> Tally:
    return into.model_copy(update={name: getattr(into, name) + value for name, value in more.items()})


def _score(case: Case, line: int | None, report: AssistedReview, tally: Tally) -> tuple[Tally, bool]:
    found = near = reproduced = refuted = False
    false = false_refuted = false_reproduced = 0
    for claim in report.claims:
        locator = claim.finding.citations[0].locator
        assert locator.kind == "git"  # noqa: S101 - Finding validates this
        first, last = locator.line_start or 0, locator.line_end or 0
        gap = max(first - line, line - last, 0) if line is not None and locator.path == FOLDER + case.path else None
        near = near or (gap is not None and gap <= _NEARBY)
        shown = claim.replay.standing == "reproduced"
        if gap is not None and gap <= _LINE_TOLERANCE and claim.finding.defect_class is case.defect:
            found = True
            reproduced = reproduced or shown
            refuted = refuted or claim.challenge == "refuted"
        elif claim.challenge == "refuted":
            false_refuted += 1
        else:
            false += 1
            false_reproduced += shown
    more = {"false_claims": false, "false_claims_refuted": false_refuted, "false_claims_reproduced": false_reproduced,
            "refused": len(report.refused)}  # fmt: skip
    if line is None:
        more |= {"corrections": 1, "quiet_corrections": not false}
    else:
        more |= {"seeded": 1, "found": found, "near": near, "reproduced": reproduced, "wrongly_refuted": refuted}
    return _count(tally, **more), found


def evaluate_assisted(
    plan: EvaluationPlan,
    cases: tuple[Case, ...],
    reviewers: Reviewers,
    replay_for: Callable[[Case], Replay | None],
    now: datetime | None = None,
) -> ReviewEvaluation:
    """Each case twice: the change that brings the defect in, and the change that takes it out."""
    moment = format_timestamp(now or datetime.now(UTC))
    if not plan.approved_at <= moment < plan.expires_at:
        raise GefiModelError(ReasonCode.EXPIRED, "the plan's approval does not hold now")
    if suite_digest(cases) != plan.suite_digest:
        raise GefiModelError(ReasonCode.INVALID_DIGEST, "these are not the cases of the plan")
    challenger = reviewers.challenger.describe() if reviewers.challenger else None
    if (reviewers.proposer.describe(), challenger) != (plan.proposer, plan.challenger):
        raise GefiModelError(ReasonCode.IDENTITY_MISMATCH, "these are not the models of the plan")
    models = (reviewers.proposer, *([reviewers.challenger] if reviewers.challenger else []))
    mock = any(m.integration is not Integration.INTEGRATED for m in models)
    if not mock and any(m.describe().weights_digest is None for m in models):
        raise GefiModelError(ReasonCode.IDENTITY_MISMATCH, "a real model needs the digest of its weights")
    total, classes = Tally(), dict[str, Tally]()
    missed: list[str] = []
    incomplete: list[str] = []
    tokens = 0
    for case in cases:
        if set(case.variants) != {"seeded", "clean"}:
            continue
        for old, new, line in (("clean", "seeded", expected_line(case)), ("seeded", "clean", None)):
            report = review_with_models(
                _sources(case, old), _sources(case, new), reviewers, plan.budget, replay=replay_for(case)
            )
            tokens += report.output_tokens
            total, found = _score(case, line, report, total)
            name = str(case.defect)
            classes[name], _ = _score(case, line, report, classes.get(name, Tally()))
            if line is not None and not found:
                missed.append(f"{case.case_id}: {name}")
            if any("no usable reply" in text for text in report.omitted):
                incomplete.append(f"{case.case_id}/{new}")
    return ReviewEvaluation(
        plan_digest=plan.digest(), suite_digest=plan.suite_digest, proposer=plan.proposer, challenger=plan.challenger,
        tally=total, by_class=dict(sorted(classes.items())), missed=tuple(missed), incomplete=tuple(incomplete),
        output_tokens=tokens, integration=Integration.MOCK if mock else Integration.INTEGRATED,
        blockers=_blockers(plan, mock=mock, independent=reviewers.independent), measured_at=moment,
    )  # fmt: skip


def _blockers(plan: EvaluationPlan, *, mock: bool, independent: bool) -> tuple[FailureReason, ...]:
    found: Mapping[str, tuple[bool, str]] = {
        "not_a_real_model": (mock, "A script answered. This shows that the pipeline runs, and nothing about a model"),
        "cases_exposed": (plan.cases_exposed, "The pipeline's author or the model could have seen these cases"),
        "no_independent_challenger": (not independent, "No model with other weights tried to refute the claims"),
        "synthetic_cases_only": (True, "The cases are short synthetic files, not product code with known defects"),
        "no_independent_acceptance": (True, "Nobody other than the evaluator has accepted this measurement"),
    }
    return tuple(FailureReason(code=code, message=text) for code, (holds, text) in found.items() if holds)


__all__ = ["EvaluationPlan", "ReviewEvaluation", "Tally", "evaluate_assisted", "suite_digest"]
