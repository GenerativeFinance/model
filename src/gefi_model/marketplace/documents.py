"""Five documents between the model repository and the product.

`Shelf` and `Listing` answer a screen. `RunRequest` asks for a supervised run and `Admission` answers it. No document
here can start a run, and none has a field that says a version is approved. The tenant is never in a document that a
browser sends: the product takes it from the session.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, Integration, Principal
from gefi_model.contracts.common import (
    Code,
    Count,
    Digest,
    Identifier,
    Model,
    ShortText,
    Timestamp,
    inconsistent,
    require_unique,
)

Availability = Literal["available", "unavailable", "withdrawn"]
Resolver = Literal["you", "provider", "evaluator", "reviewer", "owner", "platform", "nobody"]


class Explanation(Model):
    """One open point, in words for a screen. The code is stable and the text is not."""

    code: Code
    text: ShortText
    resolved_by: Resolver


class DatasetField(Model):
    """As in the product's `Dataset.fields`."""

    name: Identifier
    type: Literal["number", "string", "boolean", "timestamp"]
    unit: Annotated[str, Field(min_length=1, max_length=64)]


class DatasetNeed(Model):
    need_id: Identifier
    contract: Identifier
    fields: Annotated[tuple[DatasetField, ...], Field(min_length=1, max_length=200)]
    point_in_time: bool = Field(description="The input must be a dated view, so that no later value slips in.")
    max_age_days: Annotated[int, Field(ge=1, le=36_500)] | None = None


class DatasetOffer(Model):
    """One snapshot of the project, as the product knows it. It holds no record."""

    snapshot_id: Identifier
    snapshot_digest: Digest
    as_of: Timestamp
    fields: Annotated[tuple[DatasetField, ...], Field(min_length=1, max_length=200)]
    dated: bool
    quality_accepted: bool
    use_permitted: bool | None = Field(description="The product's own decision about its data policy. Null: not asked.")

    @model_validator(mode="after")
    def _one_meaning(self) -> Self:
        require_unique([f.name for f in self.fields], "field")
        return self


class Fit(Model):
    need_id: Identifier
    snapshot_id: Identifier | None
    compatible: bool
    problems: tuple[Explanation, ...]

    @model_validator(mode="after")
    def _reasons(self) -> Self:
        if self.compatible == bool(self.problems):
            raise inconsistent("a dataset fits exactly when there is no problem")
        return self


class Decisions(Model):
    """Five answers that stay apart. Good tool use is no financial validity."""

    engineering: Code
    connector: Code
    financial_validity: Code
    independent_review: Code
    release: Code


class Licence(Model):
    purpose: Identifier
    valid_until: Timestamp | None = Field(description="Null if no licence holds now.")
    restrictions: Annotated[tuple[ShortText, ...], Field(max_length=20)]


class MetricView(Model):
    name: Identifier
    numerator: Count
    denominator: Count


class Evaluation(Model):
    """What was measured. A screen shows both numbers of a metric, and never only a percentage."""

    suite_id: Identifier
    suite_digest: Digest
    receipt_digest: Digest
    outcome: Literal["qualified", "not_qualified", "inconclusive"]
    metrics: tuple[MetricView, ...]
    limits: tuple[ShortText, ...]
    valid_until: Timestamp


class Listing(Contract):
    """One exact version for one purpose, in one project, at one time."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-listing.v1"
    contract: Literal["gefi.model.specialist-listing.v1"] = "gefi.model.specialist-listing.v1"

    model_id: Identifier
    version: Identifier
    release_digest: Digest = Field(description="Of the exact configurations that run together.")
    title: ShortText
    tasks: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=20)]
    limitations: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=20)]
    purpose: Identifier
    revision: Digest = Field(description="Send it back with a run request.")
    asked_at: Timestamp
    availability: Availability
    decisions: Decisions
    explanations: tuple[Explanation, ...]
    datasets: tuple[DatasetNeed, ...]
    fits: tuple[Fit, ...] = ()
    licence: Licence
    evaluation: Evaluation | None
    successor: Identifier | None = None
    actions: tuple[Literal["read_evidence", "request_supervised_run", "read_reasons", "appeal"], ...]
    integration: Integration

    @model_validator(mode="after")
    def _honest(self) -> Self:
        free = self.availability == "available"
        if free == bool(self.explanations):
            raise inconsistent("a version is available exactly when no point is open")
        if free != ("request_supervised_run" in self.actions):
            raise inconsistent("a run can be requested exactly when the version is available")
        if free and (self.integration is not Integration.INTEGRATED or self.evaluation is None):
            raise inconsistent("a version from mock parts or without an evaluation is not available")
        if free and self.evaluation is not None and self.evaluation.outcome != "qualified":
            raise inconsistent("an available version has a qualified evaluation")
        if free and self.licence.valid_until is None:
            raise inconsistent("an available version has a licence")
        if free and self.licence.valid_until is not None and self.licence.valid_until <= self.asked_at:
            raise inconsistent("the licence of an available version still holds")
        if free and self.evaluation is not None and self.evaluation.valid_until <= self.asked_at:
            raise inconsistent("the evaluation of an available version still holds")
        if self.fits and [f.need_id for f in self.fits] != [n.need_id for n in self.datasets]:
            raise inconsistent("either every input was compared with a dataset or none")
        if self.licence.purpose != self.purpose:
            raise inconsistent("the licence is for the purpose of the listing")
        return self


class Shelf(Contract):
    """The versions that a project may ask for. What does not qualify is not here, and neither is its number."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-shelf.v1"
    contract: Literal["gefi.model.specialist-shelf.v1"] = "gefi.model.specialist-shelf.v1"

    project_id: Identifier
    purpose: Identifier
    revision: Digest
    asked_at: Timestamp
    state: Literal["listed", "empty", "unavailable"] = Field(
        description="`empty` is an answer. `unavailable` means that there was none; do not show it as empty."
    )
    complete: bool = Field(description="False: the list is right, and there may be more. Say so and offer a retry.")
    listings: tuple[Listing, ...]
    integration: Integration

    @model_validator(mode="after")
    def _state_matches(self) -> Self:
        if self.state != "listed" and self.complete != (self.state == "empty"):
            raise inconsistent("only a complete answer can say that nothing is listed")
        if (self.state == "listed") != bool(self.listings):
            raise inconsistent("the state must say whether something is listed")
        if any(x.availability != "available" or x.purpose != self.purpose for x in self.listings):
            raise inconsistent("a shelf holds available versions for its own purpose only")
        if any(x.revision != self.revision for x in self.listings):
            raise inconsistent("all listings of a shelf rest on the same knowledge")
        return self


class RunRequest(Contract):
    """A person in a project asks for one supervised run. The product adds the tenant from its own session."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-run-request.v1"
    contract: Literal["gefi.model.specialist-run-request.v1"] = "gefi.model.specialist-run-request.v1"

    run_id: Identifier = Field(description="Made once by the client. A retry sends the same one.")
    project_id: Identifier
    model_id: Identifier
    version: Identifier
    purpose: Identifier
    shown_revision: Digest
    datasets: Annotated[dict[Identifier, DatasetOffer], Field(max_length=32)] = Field(
        description="One snapshot for each need. The product fills this in from its own records, not from the browser."
    )
    requested_by: Principal

    @model_validator(mode="after")
    def _person(self) -> Self:
        if self.requested_by.kind != "human":
            raise inconsistent("a person asks for a supervised run")
        return self


class Admission(Contract):
    """The answer to a run request. The best one is that a person may now decide about the run."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-admission.v1"
    contract: Literal["gefi.model.specialist-admission.v1"] = "gefi.model.specialist-admission.v1"

    run_id: Identifier
    state: Literal["awaiting_person", "refused"]
    explanations: tuple[Explanation, ...]
    look_again: bool = Field(description="What is known has changed since the screen was drawn. Read the listing anew.")
    repeated: bool
    record: Digest | None = Field(description="Seal of the kept record of this run, if there is one.")
    executed: Literal[False] = False

    @model_validator(mode="after")
    def _reasons(self) -> Self:
        if (self.state == "refused") != bool(self.explanations):
            raise inconsistent("a refusal has a reason, and only a refusal")
        if self.state == "awaiting_person" and self.record is None:
            raise inconsistent("an admitted run has a record")
        return self


class Comparison(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.specialist-comparison.v1"
    contract: Literal["gefi.model.specialist-comparison.v1"] = "gefi.model.specialist-comparison.v1"

    first: Annotated[tuple[Identifier, Identifier], Field(description="Model ID and version.")]
    second: tuple[Identifier, Identifier]
    comparable: bool
    explanations: tuple[Explanation, ...]
    suite_digest: Digest | None
    metrics: dict[Identifier, tuple[MetricView, MetricView]]

    @model_validator(mode="after")
    def _only_like_with_like(self) -> Self:
        if self.comparable == bool(self.explanations):
            raise inconsistent("two versions can be compared exactly when nothing is missing")
        if self.comparable != (self.suite_digest is not None) or (self.metrics and not self.comparable):
            raise inconsistent("only a comparison over one suite shows numbers")
        return self


class Appeal(Contract):
    """A person disputes reasons that a listing showed. What they wrote stays with the product; here is its digest."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-appeal.v1"
    contract: Literal["gefi.model.specialist-appeal.v1"] = "gefi.model.specialist-appeal.v1"

    appeal_id: Identifier = Field(description="Made once by the client. A retry sends the same one.")
    project_id: Identifier
    model_id: Identifier
    version: Identifier
    purpose: Identifier
    shown_revision: Digest
    about: Annotated[tuple[Code, ...], Field(min_length=1, max_length=50)] = Field(
        description="Codes from the listing."
    )
    statement_digest: Digest
    filed_by: Principal

    @model_validator(mode="after")
    def _person(self) -> Self:
        require_unique(self.about, "reason")
        if self.filed_by.kind != "human":
            raise inconsistent("a person files an appeal")
        return self


class AppealView(Contract):
    """Where an appeal stands. An upheld appeal opens nothing: the owner of each reason has to change it."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-appeal-view.v1"
    contract: Literal["gefi.model.specialist-appeal-view.v1"] = "gefi.model.specialist-appeal-view.v1"

    appeal_id: Identifier
    state: Literal["received", "refused", "upheld", "rejected"]
    explanations: tuple[Explanation, ...] = Field(description="Why it was refused. Otherwise empty.")
    still_open: tuple[Explanation, ...] = Field(description="Reasons of the appeal that still hold now.")
    look_again: bool
    repeated: bool
    record: Digest | None
    decided_at: Timestamp | None
    changes_eligibility: Literal[False] = False

    @model_validator(mode="after")
    def _whole(self) -> Self:
        refused = self.state == "refused"
        if refused != bool(self.explanations) or refused != (self.record is None):
            raise inconsistent("a refused appeal has a reason and no record, and every other one has a record")
        if (self.decided_at is not None) != (self.state in ("upheld", "rejected")):
            raise inconsistent("exactly a decided appeal has the time of its decision")
        return self
