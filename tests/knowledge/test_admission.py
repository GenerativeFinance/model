"""Policy vectors for issue #4: what may influence an answer, and what must not."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from knowledge_support import (
    DECISION,
    FAR,
    GIT,
    LATER,
    PAST,
    POLICY,
    READ,
    RERUN,
    FakeClock,
    H,
    admit,
    claim,
    evidence,
    granted,
    refuses,
    right,
    source,
    store,
)
from pydantic import ValidationError

from gefi_model.knowledge.policy import AdmissionPolicy
from gefi_model.knowledge.research import ResearchStore


@pytest.fixture
def db() -> Iterator[ResearchStore]:
    with store() as opened:
        yield opened


def served(db: ResearchStore, **kwargs: Any) -> list[str]:
    return [item["claim"].claim_id for item in db.serve(**kwargs)["items"]]


# Rights


def test_access_to_a_source_grants_nothing(db: ResearchStore) -> None:
    db.register_source(source())
    assert set(db.rights_state("doc-a", "r1").values()) == {"absent"}
    db.submit(claim())
    refuses("right_absent_storage", db.decide, "c1", reviewer="reviewer", decision="admit", reason="r")


def test_a_link_is_not_a_basis_for_a_right(db: ResearchStore) -> None:
    db.register_source(source())
    with pytest.raises(ValidationError):
        right("rag", basis="public_link")


def test_each_use_needs_its_own_right(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim())
    assert served(db) == served(db, use="retrieval") == served(db, use="embedding") == ["c1"]
    for use in ("training", "export", "commercial"):
        assert served(db, use=use) == []
    assert db.problems("c1", "training") == ["right_absent_training"]


@pytest.mark.parametrize(("decision", "expected"), [("denied", "right_denied_rag"), ("unknown", "right_unknown_rag")])
def test_a_later_refusal_withdraws_the_claim(db: ResearchStore, decision: str, expected: str) -> None:
    granted(db)
    admit(db, claim())
    db.decide_right(right("rag", decision=decision))
    assert expected in db.problems("c1")
    assert served(db) == []


def test_expired_rights_stop_the_claim_and_a_new_grant_needs_a_new_review() -> None:
    clock = FakeClock()
    with store(clock=clock) as db:
        granted(db, expires_at=LATER)
        admit(db, claim())
        clock.now = LATER
        assert "right_expired_rag" in db.problems("c1")
        for kind in ("storage", "index", "rag"):
            db.decide_right(right(kind, decided_at=LATER))
        assert db.problems("c1") == ["review_stale"]
        db.decide("c1", reviewer="reviewer-2", decision="admit", reason="Renewed.")
        assert db.problems("c1") == []


def test_mixed_grants_use_the_narrowest_source(db: ResearchStore) -> None:
    granted(db, "doc-a", kinds=(*READ, "training"))
    granted(db, "doc-b")
    admit(db, claim(evidence=(evidence("doc-a"), evidence("doc-b"))))
    assert db.problems("c1", "rag") == []
    assert db.problems("c1", "training") == ["right_absent_training"]


def test_training_rights_do_not_flow_through_a_derived_claim(db: ResearchStore) -> None:
    granted(db, "doc-a")
    granted(db, "doc-b", kinds=(*READ, "training"))
    admit(db, claim("base", "doc-a"))
    admit(db, claim("child", "doc-b", derived_from=["base"]))
    assert db.problems("child", "training") == ["ancestor_right_absent_training"]


# Independence


def test_no_one_approves_their_own_claim_or_holds_two_roles(db: ResearchStore) -> None:
    granted(db)
    db.submit(claim())
    refuses("role_not_authorized", db.decide, "c1", reviewer="writer", decision="admit", reason="r")
    refuses("role_not_authorized", db.verify, "c1", verifier="writer", evidence_digest=H(1), outcome="confirmed")
    refuses("role_not_authorized", db.decide_right, right("rag", decided_by="reviewer"))
    refuses(
        "roles_overlap", AdmissionPolicy, "gefi", "p2", frozenset({"ann"}), frozenset(), frozenset({"Ann"}), frozenset()
    )


def test_reassigned_roles_do_not_let_an_author_review(tmp_path: Path) -> None:
    path = tmp_path / "research.db"
    with store(path) as db:
        granted(db)
        db.submit(claim())
    moved = AdmissionPolicy(
        "gefi",
        "p2",
        frozenset({"importer"}),
        frozenset({"checker"}),
        frozenset({"writer"}),
        frozenset({"rights-officer"}),
    )
    with store(path, policy=moved) as db:
        refuses("reviewer_is_author", db.decide, "c1", reviewer="writer", decision="admit", reason="r")


def test_a_policy_change_makes_reviews_stale(tmp_path: Path) -> None:
    path = tmp_path / "research.db"
    with store(path) as db:
        granted(db)
        admit(db, claim())
    changed = AdmissionPolicy(
        "gefi", "p2", POLICY.producers, POLICY.verifiers, POLICY.reviewers, POLICY.rights_officers
    )
    with store(path, policy=changed) as db:
        assert db.problems("c1") == ["review_stale"]


# Kinds stay distinct, and generated conclusions stay provisional


@pytest.mark.parametrize(
    "over",
    [
        {"origin": "ai_generated"},
        {"kind": "accepted_decision", "proof": DECISION},
        {"kind": "implementation_fact", "proof": GIT},
        {"kind": "reproduced_result", "proof": RERUN},
    ],
)
def test_everything_but_a_human_proposal_needs_independent_verification(
    db: ResearchStore, over: dict[str, Any]
) -> None:
    granted(db)
    db.submit(claim(**over))
    refuses("provisional_until_verified", db.decide, "c1", reviewer="reviewer", decision="admit", reason="r")
    assert [c.claim_id for c in db.provisional()] == ["c1"]
    assert served(db) == []
    db.verify("c1", verifier="checker", evidence_digest=H("check"), outcome="confirmed")
    db.decide("c1", reviewer="reviewer", decision="admit", reason="r")
    assert served(db) == ["c1"]


def test_a_verified_generated_proposal_is_still_a_proposal(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim(origin="ai_generated"), verify=True)
    assert db.serve()["items"][0]["standing"] == "proposal"


def test_a_kind_cannot_borrow_another_kinds_proof() -> None:
    wrong: list[dict[str, Any]] = [
        {"proof": DECISION},
        {"kind": "accepted_decision"},
        {"kind": "accepted_decision", "proof": GIT},
    ]
    for over in wrong:
        with pytest.raises(ValidationError, match="own kind of proof"):
            claim(**over)


def test_the_executor_cannot_verify_its_own_result(db: ResearchStore) -> None:
    granted(db)
    db.submit(claim(kind="reproduced_result", proof={**RERUN, "executor": "checker"}))
    refuses("verifier_ran_the_result", db.verify, "c1", verifier="checker", evidence_digest=H(3), outcome="confirmed")


def test_a_refutation_withdraws_an_admitted_claim(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim())
    db.verify("c1", verifier="checker", evidence_digest=H("counterexample"), outcome="refuted")
    assert db.problems("c1") == ["claim_refuted"]
    refuses("claim_refuted", db.decide, "c1", reviewer="reviewer", decision="admit", reason="r")


# Identity and freshness


def test_same_id_same_bytes_is_one_claim_and_other_bytes_conflict(db: ResearchStore) -> None:
    granted(db)
    assert db.submit(claim()) == db.submit(claim())
    refuses("claim_id_conflict", db.submit, claim(statement="Different."))


def test_a_new_revision_withdraws_claims_on_the_old_one_and_starts_without_rights(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim())
    db.register_source(source(revision="r2"))
    assert db.problems("c1") == ["source_revision_changed"]
    assert set(db.rights_state("doc-a", "r2").values()) == {"absent"}
    refuses("revision_content_conflict", db.register_source, source(revision="r2", content_sha256=H("other")))


def test_claims_and_sources_go_stale() -> None:
    clock = FakeClock()
    with store(clock=clock) as db:
        granted(db)
        admit(db, claim(expires_at=LATER))
        db.confirm_fresh("doc-a", "r1", actor="importer", fresh_until="2026-01-15T00:00:00Z")
        clock.now = "2026-01-16T00:00:00Z"
        assert db.problems("c1") == ["source_stale"]
        db.confirm_fresh("doc-a", "r1", actor="importer", fresh_until=FAR)
        assert db.problems("c1") == []
        clock.now = LATER
        assert db.problems("c1") == ["claim_expired"]


# Contradiction and supersession


def test_an_open_contradiction_withholds_both_until_a_reviewer_resolves_it(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim("a"))
    admit(db, claim("b"))
    identity = db.contradict("a", "b", actor="writer", evidence_digest=H("conflict"))
    assert served(db) == []
    refuses("role_not_authorized", db.resolve, identity, reviewer="writer", upheld="a")
    db.resolve(identity, reviewer="reviewer", upheld="a")
    assert served(db) == ["a"]
    assert db.problems("b") == ["contradiction_lost"]


def test_research_cannot_displace_an_accepted_decision(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim("adr", kind="accepted_decision", proof=DECISION), verify=True)
    admit(db, claim("idea"))
    db.contradict("idea", "adr", actor="writer", evidence_digest=H("conflict"))
    answer = db.serve()
    assert [(i["claim"].claim_id, i["contested"]) for i in answer["items"]] == [("adr", True)]
    db.submit(claim("replacement", supersedes=["adr"]))
    refuses("decision_needs_decision", db.decide, "replacement", reviewer="reviewer", decision="admit", reason="r")
    admit(db, claim("adr-2", kind="accepted_decision", proof=DECISION, supersedes=["adr"]), verify=True)
    assert db.problems("adr") == ["claim_superseded"]


def test_claims_derived_from_a_superseded_claim_stop(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim("old"))
    admit(db, claim("child", derived_from=["old"]))
    admit(db, claim("new", supersedes=["old"]))
    assert db.problems("child") == ["ancestor_claim_superseded"]


# Revocation


def test_revoking_a_source_takes_every_descendant_and_nothing_else(db: ResearchStore) -> None:
    granted(db, "doc-a")
    granted(db, "doc-b")
    admit(db, claim("a", "doc-a"))
    admit(db, claim("a-child", "doc-b", derived_from=["a"]))
    admit(db, claim("b", "doc-b"))
    cache = db.register_derivative("answer-1", kind="cache", use="rag", parents=["claim:a-child"], actor="importer")
    document = db.register_derivative("note-1", kind="document", use="rag", parents=[cache], actor="importer")
    other = db.register_derivative("answer-2", kind="cache", use="rag", parents=["claim:b"], actor="importer")
    before = db.epoch
    result = db.revoke("source:doc-a", actor="rights-officer", reason="permission_withdrawn", purge=True)
    assert set(result["invalidated"]) == {"source:doc-a@r1", "claim:a", "claim:a-child", cache, document}
    assert result["epoch"] > before
    assert served(db) == ["b"]
    assert db.node_problems(other) == []
    assert db.node_problems(document) == ["derivative_revoked"]
    stone = db.tombstone("claim:a")
    assert stone is not None
    assert stone["reason"] == "permission_withdrawn"
    assert "Synthetic" not in str(stone)
    assert db.db.execute("SELECT body FROM claims WHERE claim_id = 'a'").fetchone()[0] is None
    refuses("claim_purged", db.decide, "a", reviewer="reviewer", decision="admit", reason="r")
    refuses("source_revoked", db.register_source, source(revision="r2"))


def test_a_cache_falls_with_its_rights_even_without_a_revocation_event(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim())
    cache = db.register_derivative("answer", kind="cache", use="rag", parents=["claim:c1"], actor="importer")
    assert db.node_problems(cache) == []
    db.decide_right(right("rag", decision="denied"))
    assert "right_denied_rag" in db.node_problems(cache)


def test_a_derivative_cannot_be_built_for_a_use_its_parents_lack(db: ResearchStore) -> None:
    granted(db)
    admit(db, claim())
    refuses(
        "parent_unusable",
        db.register_derivative,
        "set",
        kind="dataset",
        use="training",
        parents=["claim:c1"],
        actor="importer",
    )


def test_decisions_dated_in_the_future_are_refused(db: ResearchStore) -> None:
    db.register_source(source())
    refuses("decided_in_future", db.decide_right, right("rag", decided_at=FAR))
    refuses("observed_in_future", db.register_source, source("doc-z", observed_at=LATER))
    refuses("known_in_future", db.submit, claim(known_at=LATER, valid_from=PAST))
