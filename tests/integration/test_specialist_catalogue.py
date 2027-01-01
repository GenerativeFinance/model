"""Trust-boundary integration tests with synthetic scientific, knowledge and publication records."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from integration.test_capability_qualification import END, NOW, OWNER, PROFILE, assessment, scope
from pydantic import ValidationError

from gefi_model.canonical import digest
from gefi_model.contracts import Integration
from gefi_model.errors import PolicyError, ReasonCode
from gefi_model.marketplace.documents import Decisions, Evaluation, Explanation, Licence, Listing
from gefi_model.marketplace.portfolio import (
    KnowledgeBinding,
    PortfolioRequest,
    Publication,
    SpecialistCatalogue,
    knowledge_features,
    specialist_catalogue,
)
from gefi_model.science.capabilities import Assessment, CapabilityRequest, CapabilityScope, Target

KNOWLEDGE_UNTIL = "2026-01-10T00:00:00Z"


def record(capability: str, version: str = PROFILE.version) -> tuple[Assessment, Publication]:
    selected = scope(capability)
    profile = selected.specialist.model_copy(update={"version": version})
    package, feature = digest([capability, version, "knowledge"]), digest([capability, "features"])
    selected = selected.model_copy(update={"specialist": profile, "features": knowledge_features(feature, package)})
    found = assessment(selected)
    assert found.receipt
    release = digest([version, "release"])
    listing = Listing(
        model_id=profile.model_id,
        version=version,
        release_digest=release,
        title="Synthetic fixture",
        tasks=("Research",),
        limitations=("Fixture only",),
        purpose=profile.purpose,
        revision=digest([version, "marketplace"]),
        asked_at=NOW,
        availability="available",
        decisions=Decisions(
            engineering="not_used",
            connector="not_used",
            financial_validity="supported",
            independent_review="approved",
            release="authorized",
        ),
        explanations=(),
        datasets=(),
        licence=Licence(purpose=profile.purpose, valid_until=END, restrictions=()),
        evaluation=Evaluation(
            suite_id="version-wide",
            suite_digest=digest("listing suite"),
            receipt_digest=digest("version-wide receipt"),
            outcome="qualified",
            metrics=(),
            limits=(),
            valid_until=END,
        ),
        actions=("request_supervised_run",),
        integration=Integration.INTEGRATED,
    )
    return found, Publication(
        scope=selected.identity,
        configuration=profile.configuration,
        scientific_receipt=found.receipt.digest(),
        version_owner=OWNER,
        features=feature,
        knowledge=KnowledgeBinding(
            subject=profile,
            package=package,
            integration=Integration.INTEGRATED,
            permitted=True,
            valid_until=KNOWLEDGE_UNTIL,
        ),
        listing=listing,
        active_release=release,
        release_valid_until=END,
    )


class Authority:
    """Injected trusted shapes exercise gating only. No real approval or resource exists in these tests."""

    integration = Integration.INTEGRATED

    def __init__(self, *sources: tuple[Assessment, Publication]) -> None:
        self.reads: list[str] = []
        self.version = 0
        self.allowed = True
        self.assessments = {item.identity for item, _ in sources}
        self.publications = {item.scope.identity: publication for item, publication in sources}
        self.active_release = max(
            (publication for _, publication in sources), key=lambda publication: publication.listing.version
        ).active_release
        self.on_read: Callable[[], None] = lambda: None

    def permits_read(self, tenant: str, project: str, purpose: str) -> bool:
        return self.allowed and (tenant, project, purpose) == (PROFILE.tenant, PROFILE.project, PROFILE.purpose)

    def revision(self) -> str:
        return digest(self.version)

    def verify(self, assessment: str, scope: CapabilityScope, now: str) -> str | None:
        return END if assessment in self.assessments and scope.identity in self.publications else None

    def publication(self, scope: CapabilityScope, now: str) -> Publication:
        self.reads.append(scope.identity)
        self.on_read()
        return self.publications[scope.identity].model_copy(update={"active_release": self.active_release})


def request(item: Assessment, *extra: Assessment, others: tuple[CapabilityScope, ...] = ()) -> PortfolioRequest:
    requests: dict[str, list[Assessment]] = {}
    for value in (item, *extra):
        requests.setdefault(value.scope.specialist.version, []).append(value)
    return PortfolioRequest(
        tenant=PROFILE.tenant,
        project=PROFILE.project,
        purpose=PROFILE.purpose,
        candidates=tuple(
            CapabilityRequest(
                specialist=records[0].scope.specialist,
                targets=tuple(
                    Target(scope=target)
                    for target in (*(entry.scope for entry in records), *others)
                    if target.specialist == records[0].scope.specialist
                ),
                assessments=tuple(records),
            )
            for records in requests.values()
        ),
    )


def available(result: SpecialistCatalogue) -> list[str | None]:
    assert not result.authorizes
    return [row.scope for entry in result.entries for row in entry.capabilities if row.status != "disabled"]


def test_selective_catalogue_and_separate_version_wide_receipt() -> None:
    science, publication = record("structured_chart_reading")
    others = tuple(
        scope(name)
        for name in (
            "deterministic_calculation",
            "economic_reasoning",
            "market_pattern_recognition",
            "forecasting",
            "scenario_analysis",
        )
    )
    port = Authority((science, publication))
    asked = request(science, others=others)
    catalogue = specialist_catalogue(asked, NOW, authority=port)
    assert available(catalogue) == port.reads == [science.scope.identity]
    row = catalogue.entries[0].capabilities[0]
    assert row.valid_until == KNOWLEDGE_UNTIL
    assert row.publication
    assert publication.listing.evaluation
    assert row.publication.scientific_receipt == publication.scientific_receipt
    assert row.publication.marketplace_receipt == publication.listing.evaluation.receipt_digest
    assert row.publication.scientific_receipt != row.publication.marketplace_receipt
    assert "fixture-tenant" not in catalogue.model_dump_json()
    assert SpecialistCatalogue.model_validate_json(catalogue.model_dump_json()) == catalogue
    assert available(specialist_catalogue(asked, NOW)) == []


@pytest.mark.parametrize(
    ("changed", "blocker"),
    [
        ({"scope": "0" * 64}, "publication_scope_changed"),
        ({"configuration": "0" * 64}, "publication_scope_changed"),
        ({"scientific_receipt": "0" * 64}, "publication_scope_changed"),
        ({"version_owner": OWNER.model_copy(update={"id": "former-owner"})}, "publication_scope_changed"),
        ({"release_valid_until": NOW}, "release_inactive_or_expired"),
        ({"features": "0" * 64}, "knowledge_unavailable_or_changed"),
    ],
)
def test_mixed_identity_and_expired_release_are_disabled(changed: dict[str, object], blocker: str) -> None:
    science, publication = record("structured_chart_reading")
    port = Authority((science, publication.model_copy(update=changed)))
    found = specialist_catalogue(request(science), NOW, authority=port).entries[0].capabilities[0]
    assert found.blockers == (blocker,)
    assert found.publication is None


def test_withdrawal_and_expiry_do_not_disclose_the_old_evidence() -> None:
    first, second = record("structured_chart_reading"), record("deterministic_calculation")
    port = Authority(first, second)
    asked = request(first[0], second[0])
    assert available(specialist_catalogue(asked, NOW, authority=port)) == [
        first[0].scope.identity,
        second[0].scope.identity,
    ]
    publication = first[1]
    stale = (
        {"knowledge": publication.knowledge.model_copy(update={"permitted": False})},
        {"knowledge": publication.knowledge.model_copy(update={"valid_until": NOW})},
        {"knowledge": publication.knowledge.model_copy(update={"package": digest("replacement package")})},
        {"listing": publication.listing.model_copy(update={"asked_at": "2026-01-01T00:00:00Z"})},
        {
            "listing": publication.listing.model_copy(
                update={
                    "availability": "withdrawn",
                    "actions": ("read_reasons",),
                    "explanations": (Explanation(code="release_withdrawn", text="Withdrawn", resolved_by="owner"),),
                }
            )
        },
    )
    for replacement in stale:
        port.version += 1
        port.publications[first[0].scope.identity] = publication.model_copy(update=replacement)
        result = specialist_catalogue(asked, NOW, authority=port)
        assert available(result) == [second[0].scope.identity]
        assert publication.knowledge.package not in result.model_dump_json()


def test_release_rollback_rechecks_previous_version_and_never_uses_retired_evidence() -> None:
    older, newer = record("structured_chart_reading"), record("structured_chart_reading", "2.0.0")
    port = Authority(older, newer)
    asked = request(newer[0], older[0])
    assert available(specialist_catalogue(asked, NOW, authority=port)) == [newer[0].scope.identity]
    port.version += 1
    port.active_release = older[1].active_release
    assert available(specialist_catalogue(asked, NOW, authority=port)) == [older[0].scope.identity]
    port.version += 1
    del port.publications[older[0].scope.identity]
    assert available(specialist_catalogue(asked, NOW, authority=port)) == []


def test_missing_independent_review_blocks_marketplace_join() -> None:
    science, publication = record("structured_chart_reading")
    port = Authority((science, publication))
    no_review = science.model_copy(update={"review": None})
    assert available(specialist_catalogue(request(no_review), NOW, authority=port)) == []
    assert port.reads == []
    review = publication.listing.decisions.model_copy(update={"independent_review": "missing"})
    port.publications[science.scope.identity] = publication.model_copy(
        update={"listing": publication.listing.model_copy(update={"decisions": review})}
    )
    assert available(specialist_catalogue(request(science), NOW, authority=port)) == []


def test_raced_publication_cannot_leave_previously_collected_rows_available() -> None:
    first, second = record("structured_chart_reading"), record("deterministic_calculation")
    port = Authority(first, second)
    asked = request(first[0], second[0])

    def change_after_first() -> None:
        if len(port.reads) == 2:
            port.version += 1

    port.on_read = change_after_first
    found = specialist_catalogue(asked, NOW, authority=port)
    assert available(found) == []
    assert found.authority_revision is None
    assert all("authority_changed_during_read" in row.blockers for row in found.entries[0].capabilities)


def test_tenant_denial_is_opaque_and_mock_has_no_publication_reads() -> None:
    science, publication = record("structured_chart_reading")
    port = Authority((science, publication))
    asked = request(science)
    port.allowed = False
    with pytest.raises(PolicyError) as error:
        specialist_catalogue(asked, NOW, authority=port)
    assert error.value.code == ReasonCode.NOT_FOUND
    port.allowed = True
    port.integration = Integration.MOCK
    assert available(specialist_catalogue(asked, NOW, authority=port)) == []
    assert port.reads == []
    with pytest.raises(ValidationError, match="exact project and purpose"):
        PortfolioRequest.model_validate(asked.model_dump() | {"tenant": "foreign"})


def test_access_withdrawn_during_read_returns_no_catalogue() -> None:
    science, publication = record("structured_chart_reading")
    port = Authority((science, publication))
    port.on_read = lambda: setattr(port, "allowed", False)
    with pytest.raises(PolicyError, match="unavailable for this scope"):
        specialist_catalogue(request(science), NOW, authority=port)
