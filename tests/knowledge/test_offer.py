"""One tenant, one version, one purpose (issues #35, #36 and #43). Every record is invented."""

from __future__ import annotations

from typing import Any

import pytest
from knowledge.test_catalogue import ONE, cells, export, profile
from knowledge.test_datasets import ALL, A, Desk, ask, cell
from knowledge_support import FAR, H, refuses, right, source

from gefi_model.contracts.common import Integration
from gefi_model.knowledge.catalogue import DatasetNeed, compile_catalogue
from gefi_model.knowledge.offer import Offer, OfferEvidence, VersionTerms

OTHER = DatasetNeed(contract="syn.other.v1", use="computation", point_in_time=True)
NOW, SOON, WHO = "2026-01-20T00:00:00Z", "2026-02-01T00:00:00Z", ("tenant-a", "SYN-1", "v1", "credit_review")

KNOWN: dict[tuple[str, str], Any] = {("SYN-1", "v1"): list}
ALLOWED: dict[str, Any] = {"tools": frozenset({"ratio_reader"}), "engines": frozenset({H("engine")})}


@pytest.fixture
def desk() -> Desk:
    found = Desk(integration=Integration.INTEGRATED)
    found.research.register_source(source("product"))
    for kind in ALL:
        found.research.decide_right(right(kind, "product"))
    found.deliver("file-1", cell("r1"), expires_at=SOON)
    found.clock.now = NOW
    found.data.freeze(A, "balances", ask(), "computation")
    return found


def terms(**over: Any) -> VersionTerms:
    fields: dict[str, Any] = {
        "model_id": "SYN-1", "version": "v1", "licence_id": "syn-licence", "licence_sha256": H("licence"),
        "limitations": ("No onward transfer.",), "tenants": ("tenant-a", "tenant-b"), "purposes": ("credit_review",),
        "not_before": "2026-01-01T00:00:00Z", "expires_at": FAR, "author": "writer", "decided_by": "rights-officer",
        "integration": Integration.INTEGRATED, **over,
    }  # fmt: skip
    return VersionTerms(**fields)


def offer(desk: Desk, **over: Any) -> Offer:
    fields: dict[str, Any] = {
        "terms": [terms()],
        "tools": frozenset({"ratio_reader"}),
        "engines": frozenset({H("engine")}),
        "knowledge": KNOWN,
        **over,
    }
    return Offer(ONE, [profile(ONE)], desk.data, **fields)


def test_only_the_asked_tenant_version_purpose_and_time_get_an_answer(desk: Desk) -> None:
    ready = offer(desk)
    assert ready.problems(*WHO, NOW) == []
    assert ready.problems("tenant-b", *WHO[1:], NOW) == ["dataset_not_admitted"]
    assert ready.problems(*WHO[:3], "marketing", NOW) == ["purpose_not_licensed", "dataset_not_admitted"]
    for unknown in (("SYN-9", "v1"), ("SYN-1", "v2")):
        assert ready.problems("tenant-a", *unknown, "credit_review", NOW) == ["profile_unknown"]
    for other in ("2026-01-10T00:00:00Z", "2026-01-20T00:02:00Z"):
        assert ready.problems(*WHO, other) == ["asked_for_another_time"]
    assert offer(desk, engines=frozenset()).problems(*WHO, NOW) == ["engine_not_registered"]
    refuses("profile_repeated", Offer, ONE, [profile(ONE)] * 2, desk.data, tools=frozenset(), engines=frozenset())


def test_the_dates_and_the_revision_name_every_change(desk: Desk) -> None:
    ready = offer(desk)
    assert ready.changes() == (SOON, FAR)
    before = ready.revision()
    assert before == offer(desk).revision() != offer(desk, tools=frozenset()).revision()
    desk.clock.now = SOON
    assert ready.problems(*WHO, SOON) == ["dataset_not_admitted"]
    assert ready.revision() == before
    desk.research.revoke("source:product", actor="rights-officer", reason="withdrawn")
    assert ready.problems(*WHO, SOON)[0] == "source_revoked"
    assert ready.revision() != before
    held = ready.revision()
    desk.deliver("file-2", cell("r2"), admit=False)
    assert ready.revision() != held


@pytest.mark.parametrize(
    ("over", "problem"),
    [
        ({"withdrawn_at": NOW}, "version_withdrawn"),
        ({"not_before": SOON}, "version_terms_not_yet_valid"),
        ({"expires_at": NOW}, "version_terms_expired"),
        ({"tenants": ("tenant-b",)}, "tenant_not_eligible"),
        ({"tenants": ()}, "tenant_not_eligible"),
        ({"purposes": ("marketing",)}, "purpose_not_licensed"),
        ({"integration": Integration.MOCK}, "version_terms_are_mock"),
        ({"version": "v2"}, "version_terms_missing"),
    ],
)
def test_the_rights_of_a_version_are_needed_as_well(desk: Desk, over: dict[str, Any], problem: str) -> None:
    assert offer(desk, terms=[terms(**over)]).problems(*WHO, NOW) == [problem]


def test_only_a_rights_officer_decides_and_never_the_author(desk: Desk) -> None:
    refuses("role_not_authorized", offer, desk, terms=[terms(decided_by="reviewer")])
    refuses("terms_repeated", offer, desk, terms=[terms(), terms(purposes=())])
    with pytest.raises(ValueError, match="author"):
        terms(author="Rights-Officer")


def test_the_evidence_names_licence_history_and_end_and_approves_nothing(desk: Desk) -> None:
    ready = offer(desk, knowledge={("SYN-1", "v1"): list})
    found = ready.evidence(*WHO, NOW)
    assert (found.problems, found.licence_id, found.limitations) == ((), "syn-licence", ("No onward transfer.",))
    assert (found.until, found.not_checked, found.revision) == (SOON, (), ready.revision())
    assert {e.standing for e in found.evaluations} == {"current"}
    for claim in ("approved", "published"):
        with pytest.raises(ValueError, match=claim):
            OfferEvidence.model_validate({**found.model_dump(), claim: True})
    unasked = offer(desk, knowledge=None)
    assert unasked.problems(*WHO, NOW) == ["knowledge_not_checked"]
    assert unasked.evidence(*WHO, NOW).not_checked == ("knowledge_not_checked",)
    # Another tenant does not learn what was agreed for this version.
    closed = offer(desk, terms=[terms(tenants=("tenant-b",))]).evidence(*WHO, NOW)
    assert (closed.licence_id, closed.limitations, closed.evaluations) == (None, (), ())


def test_an_objection_to_the_knowledge_reaches_the_offer(desk: Desk) -> None:
    ready = offer(desk, knowledge={("SYN-1", "v1"): lambda: ["knowledge_claim_revoked"]})
    assert ready.problems(*WHO, NOW) == ["knowledge_claim_revoked"]


def test_a_revoked_dataset_stops_every_specialist_that_depends_on_it(desk: Desk) -> None:
    """One specialist uses the data, the second only uses the first."""
    whole = compile_catalogue([export(cells("SYN-1"), cells("SYN-2"), cells("SYN-3"))])
    listed = [
        profile(whole),
        profile(whole, model_id="SYN-2", datasets=(OTHER,), dependencies=("SYN-1",)),
        profile(whole, model_id="SYN-3", datasets=(OTHER,)),
    ]
    held = [terms(model_id=p.model_id) for p in listed]
    asked: dict[tuple[str, str], Any] = {(p.model_id, p.version): list for p in listed}
    ready = Offer(
        whole,
        listed,
        desk.data,
        knowledge=asked,
        tools=frozenset({"ratio_reader"}),
        engines=frozenset({H("engine")}),
        terms=held,
    )
    assert ready.users_of("tenant-a", "balances") == (("SYN-1", "v1"), ("SYN-2", "v1"))
    refuses("dataset_unknown", ready.users_of, "tenant-b", "balances")
    before = {p.model_id: ready.problems("tenant-a", p.model_id, "v1", "credit_review", NOW) for p in listed}
    assert before["SYN-1"] == []
    desk.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    after = {p.model_id: ready.problems("tenant-a", p.model_id, "v1", "credit_review", NOW) for p in listed}
    assert after["SYN-1"] == ["dataset_not_admitted"]
    assert set(after["SYN-2"]) - set(before["SYN-2"]) == {"dependency_ineligible"}
    assert after["SYN-3"] == before["SYN-3"]


@pytest.mark.parametrize("when", [NOW, "2026-01-10T00:00:00Z", "2026-01-20T00:02:00Z"])
def test_a_stranger_learns_no_licence_at_any_time(desk: Desk, when: str) -> None:
    """A question about another time ends early. It must not end before the tenant is checked."""
    closed = offer(desk, terms=[terms(tenants=("tenant-b",))]).evidence(*WHO, when)
    assert closed.problems
    assert (closed.licence_id, closed.limitations, closed.evaluations) == (None, (), ())


def test_versions_of_other_tenants_are_left_out_and_that_is_said(desk: Desk) -> None:
    listed = [profile(ONE), profile(ONE, version="v0")]
    old = terms(version="v0", tenants=("tenant-b",))
    for given in ([terms()], [terms(), old]):
        found = Offer(ONE, listed, desk.data, terms=given, **ALLOWED).evidence(*WHO, NOW)
        assert {e.version for e in found.evaluations} == {"v1"}
        assert "other_versions_withheld" in found.not_checked
    both = [terms(), terms(version="v0")]
    found = Offer(ONE, listed, desk.data, terms=both, **ALLOWED).evidence(*WHO, NOW)
    assert {e.version for e in found.evaluations} == {"v0", "v1"}
    assert "other_versions_withheld" not in found.not_checked


def test_a_new_objection_changes_the_revision_without_a_write(desk: Desk) -> None:
    objections: list[str] = []
    ready = offer(desk, knowledge={("SYN-1", "v1"): lambda: objections})
    before = ready.revision()
    assert ready.revision() == before
    objections.append("engine_or_its_terms_changed")
    assert ready.revision() != before


def test_evidence_and_its_revision_belong_together(desk: Desk) -> None:
    """A write while the answer is made leads to a new answer. When it never settles, there is none."""
    calls = 0

    def writes_once() -> list[str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            desk.research.revoke("source:product", actor="rights-officer", reason="withdrawn")
        return []

    ready = offer(desk, knowledge={("SYN-1", "v1"): writes_once})
    found = ready.evidence(*WHO, NOW)
    assert "source_revoked" in found.problems
    assert found.revision == ready.revision()
    restless = iter(range(1_000))
    never = offer(desk, knowledge={("SYN-1", "v1"): lambda: [f"objection_{next(restless)}"]})
    refuses("offer_changed_meanwhile", never.evidence, *WHO, NOW)
