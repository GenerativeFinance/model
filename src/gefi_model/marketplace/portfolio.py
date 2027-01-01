"""Read-only availability for exact specialist capabilities and releases."""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated, ClassVar, Literal, Protocol, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts import Contract, Integration, Principal
from gefi_model.contracts.common import Code, Digest, GitSha, Identifier, Model, Timestamp, inconsistent
from gefi_model.errors import PolicyError, ReasonCode
from gefi_model.marketplace.documents import Listing
from gefi_model.science.capabilities import (
    CAPABILITIES,
    Capability,
    CapabilityAuthority,
    CapabilityRequest,
    CapabilityRow,
    CapabilityScope,
    Measurements,
    SpecialistBinding,
    authority_revision,
    capability_matrix,
)


class PortfolioRequest(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.specialist-availability-request.v1"
    contract: Literal["gefi.model.specialist-availability-request.v1"] = "gefi.model.specialist-availability-request.v1"

    tenant: Identifier
    project: Identifier
    purpose: Identifier
    candidates: Annotated[tuple[CapabilityRequest, ...], Field(max_length=400)]

    @model_validator(mode="after")
    def _one_project(self) -> Self:
        versions = set()
        for candidate in self.candidates:
            subject = candidate.specialist
            key = (subject.model_id, subject.version)
            if (subject.tenant, subject.project, subject.purpose) != (self.tenant, self.project, self.purpose):
                raise inconsistent("all candidates must belong to this exact project and purpose")
            if key in versions:
                raise inconsistent("one configuration per model version")
            versions.add(key)
        return self


class KnowledgeBinding(Model):
    """Minimum verified metadata from the knowledge owner. It contains no claim or source text."""

    subject: SpecialistBinding
    package: Digest
    integration: Integration
    permitted: bool
    valid_until: Timestamp


def knowledge_features(features: Digest, package: Digest) -> str:
    """Bind the existing capability feature identity to the exact knowledge package used in evaluation."""
    return digest(["gefi.model.specialist-knowledge-features.v1", features, package])


class Publication(Model):
    """Current product and knowledge evidence for a single scope, resolved by the host."""

    scope: Digest
    configuration: Digest
    scientific_receipt: Digest
    version_owner: Principal
    features: Digest
    knowledge: KnowledgeBinding
    listing: Listing
    active_release: Digest
    release_valid_until: Timestamp


class PortfolioAuthority(CapabilityAuthority, Protocol):
    """Trusted, authenticated scope and clock belong to the host.

    Include the current release pointer, licence, marketplace, knowledge and scientific authority in
    revision(). Advance it on change, including rollback. Read publication() from current grants and
    admitted knowledge for this exact scope. A cached wire document is insufficient evidence.
    """

    @property
    def integration(self) -> Integration: ...

    def permits_read(self, tenant: Identifier, project: Identifier, purpose: Identifier) -> bool: ...

    def publication(self, scope: CapabilityScope, now: Timestamp) -> Publication | None: ...


class PublicationReference(Model):
    release: Digest
    marketplace_revision: Digest
    knowledge_package: Digest
    scientific_receipt: Digest
    marketplace_receipt: Digest


class AvailabilityRow(Model):
    capability: Capability
    scope: Digest | None
    market: Identifier | None
    horizon: Identifier | None
    question_type: Identifier | None
    status: Literal["disabled", "request_supervised_review"]
    blockers: tuple[Code, ...]
    publication: PublicationReference | None = None
    valid_until: Timestamp | None = None
    measurements: Measurements | None = None
    last_evaluated_at: Timestamp | None = None
    limitations: tuple[Code, ...] = ()

    @model_validator(mode="after")
    def _honest(self) -> Self:
        ready = self.status == "request_supervised_review"
        if ready == bool(self.blockers):
            raise inconsistent("a disabled row must explain why it is disabled")
        if ready != (self.publication is not None) or ready != (self.valid_until is not None):
            raise inconsistent("availability needs current publication evidence and expiry")
        if ready and (self.scope is None or self.question_type is None or self.last_evaluated_at is None):
            raise inconsistent("availability needs an exact scope and evaluation time")
        if not ready and (self.measurements is not None or self.last_evaluated_at is not None or self.limitations):
            raise inconsistent("only current verified evidence contributes measurements or limitations")
        return self


class CatalogueEntry(Model):
    model_id: Identifier
    version: Identifier
    configuration: Digest
    product_revision: GitSha
    capabilities: Annotated[tuple[AvailabilityRow, ...], Field(min_length=8, max_length=71)]

    @model_validator(mode="after")
    def _all_capabilities(self) -> Self:
        groups: dict[Capability, list[Digest | None]] = defaultdict(list)
        for row in self.capabilities:
            groups[row.capability].append(row.scope)
        if set(groups) != set(CAPABILITIES):
            raise inconsistent("a version must report all capabilities")
        for scopes in groups.values():
            if len(set(scopes)) != len(scopes) or (None in scopes and len(scopes) > 1):
                raise inconsistent("a capability reports distinct scopes or one missing row")
        return self


class SpecialistCatalogue(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.specialist-availability-catalogue.v1"
    contract: Literal["gefi.model.specialist-availability-catalogue.v1"] = (
        "gefi.model.specialist-availability-catalogue.v1"
    )

    project: Identifier
    purpose: Identifier
    asked_at: Timestamp
    integration: Integration
    authority_revision: Digest | None
    entries: Annotated[tuple[CatalogueEntry, ...], Field(max_length=400)]
    authorizes: Literal[False] = False

    @model_validator(mode="after")
    def _fresh(self) -> Self:
        versions = [(entry.model_id, entry.version) for entry in self.entries]
        if versions != sorted(set(versions)):
            raise inconsistent("the catalogue contains distinct, ordered model versions")
        for entry in self.entries:
            for row in entry.capabilities:
                if row.valid_until is not None and (
                    self.integration is not Integration.INTEGRATED
                    or self.authority_revision is None
                    or row.last_evaluated_at is None
                    or not row.last_evaluated_at <= self.asked_at < row.valid_until
                ):
                    raise inconsistent("mock, stale or unverified catalogues have no available capabilities")
        return self


def _blocked(row: CapabilityRow | AvailabilityRow, *reasons: Code) -> AvailabilityRow:
    return AvailabilityRow(
        capability=row.capability,
        scope=row.scope,
        market=row.market,
        horizon=row.horizon,
        question_type=row.question_type,
        status="disabled",
        blockers=tuple(sorted({*row.blockers, *reasons})),
    )


def _project_row(
    row: CapabilityRow,
    scope: CapabilityScope | None,
    owner: Principal | None,
    now: Timestamp,
    authority: PortfolioAuthority | None,
) -> AvailabilityRow:
    if scope is None or row.status != "ready_for_owner":
        return _blocked(row)
    if authority is None or row.receipt is None or row.valid_until is None:
        return _blocked(row, "publication_unverified")
    try:
        current = authority.publication(scope, now)
    except Exception:  # noqa: BLE001 - a failed authority read cannot publish availability
        return _blocked(row, "publication_unavailable")
    if not isinstance(current, Publication):
        return _blocked(row, "publication_unavailable")

    subject, knowledge, listing = scope.specialist, current.knowledge, current.listing
    evaluation = listing.evaluation
    if (
        current.scope != scope.identity
        or current.configuration != subject.configuration
        or current.scientific_receipt != row.receipt
        or current.version_owner != owner
        or knowledge.subject != subject
    ):
        return _blocked(row, "publication_scope_changed")
    if (
        knowledge.integration is not Integration.INTEGRATED
        or not knowledge.permitted
        or knowledge.valid_until <= now
        or knowledge_features(current.features, knowledge.package) != scope.features
    ):
        return _blocked(row, "knowledge_unavailable_or_changed")
    if listing.release_digest != current.active_release or current.release_valid_until <= now:
        return _blocked(row, "release_inactive_or_expired")
    if (
        (listing.model_id, listing.version, listing.purpose) != (subject.model_id, subject.version, subject.purpose)
        or listing.asked_at != now
        or listing.integration is not Integration.INTEGRATED
        or listing.availability != "available"
        or listing.decisions.financial_validity != "supported"
        or listing.decisions.independent_review != "approved"
        or listing.decisions.release != "authorized"
        or listing.licence.valid_until is None
        or listing.licence.valid_until <= now
        or evaluation is None
        or evaluation.valid_until <= now
    ):
        return _blocked(row, "marketplace_unavailable_or_changed")
    return AvailabilityRow(
        capability=row.capability,
        scope=row.scope,
        market=row.market,
        horizon=row.horizon,
        question_type=row.question_type,
        status="request_supervised_review",
        blockers=(),
        publication=PublicationReference(
            release=current.active_release,
            marketplace_revision=listing.revision,
            knowledge_package=knowledge.package,
            scientific_receipt=row.receipt,
            marketplace_receipt=evaluation.receipt_digest,
        ),
        valid_until=min(
            row.valid_until,
            knowledge.valid_until,
            current.release_valid_until,
            listing.licence.valid_until,
            evaluation.valid_until,
        ),
        measurements=row.measurements,
        last_evaluated_at=row.last_evaluated_at,
        limitations=row.limitations,
    )


def specialist_catalogue(
    request: PortfolioRequest, now: Timestamp, *, authority: PortfolioAuthority | None = None
) -> SpecialistCatalogue:
    """Evaluate every requested capability afresh. A changed authority invalidates the response."""
    if authority is not None and not authority.permits_read(request.tenant, request.project, request.purpose):
        raise PolicyError(ReasonCode.NOT_FOUND, "specialist catalogue unavailable for this scope")
    port = authority if authority is not None and authority.integration is Integration.INTEGRATED else None
    revision = authority_revision(port)
    entries = []
    ordered = sorted(
        request.candidates, key=lambda candidate: (candidate.specialist.model_id, candidate.specialist.version)
    )
    for candidate in ordered:
        subject = candidate.specialist
        scopes = {target.scope.identity: target.scope for target in candidate.targets}
        owners = {
            assessment.scope.identity: assessment.receipt.owner
            for assessment in candidate.assessments
            if assessment.receipt is not None
        }
        matrix = capability_matrix(candidate, now, authority=port if revision is not None else None)
        rows = sorted(matrix.rows, key=lambda row: (CAPABILITIES.index(row.capability), row.scope or ""))
        entries.append(
            CatalogueEntry(
                model_id=subject.model_id,
                version=subject.version,
                configuration=subject.configuration,
                product_revision=subject.product_revision,
                capabilities=tuple(
                    _project_row(row, scopes.get(row.scope or ""), owners.get(row.scope or ""), now, port)
                    for row in rows
                ),
            )
        )
    if authority is not None and not authority.permits_read(request.tenant, request.project, request.purpose):
        raise PolicyError(ReasonCode.NOT_FOUND, "specialist catalogue unavailable for this scope")
    if revision is not None and revision != authority_revision(port):
        revision = None
        entries = [
            entry.model_copy(
                update={
                    "capabilities": tuple(_blocked(row, "authority_changed_during_read") for row in entry.capabilities)
                }
            )
            for entry in entries
        ]
    return SpecialistCatalogue(
        project=request.project,
        purpose=request.purpose,
        asked_at=now,
        integration=Integration.INTEGRATED if revision is not None else Integration.MOCK,
        authority_revision=revision,
        entries=tuple(entries),
    )
