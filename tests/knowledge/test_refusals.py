"""Every refusal of the research store that no larger story covers. Each line fails if its check is removed."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from knowledge_support import (
    DECISION,
    FAR,
    GUARD,
    LATER,
    NOW,
    POLICY,
    RERUN,
    SEALED,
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
)  # fmt: skip

from gefi_model.knowledge.holdout import EvaluationRefs, HoldoutGuard
from gefi_model.knowledge.memory import MAX_NOTE, TaskMemory
from gefi_model.knowledge.policy import AdmissionPolicy, rights_for
from gefi_model.knowledge.research import MAX_DEPTH, ResearchStore
from gefi_model.knowledge.storage import _statements


@pytest.fixture
def db() -> Iterator[ResearchStore]:
    with store() as opened:
        granted(opened)
        yield opened


def test_sources(db: ResearchStore) -> None:
    db.register_source(source(revision="r2"))
    refuses("revision_not_current", db.register_source, source(revision="r1"))
    refuses("source_identity_conflict", db.register_source, source(revision="r3", system="web"))
    refuses("observed_in_future", db.register_source, source("doc-b", observed_at=LATER))
    refuses("freshness_invalid", db.confirm_fresh, "doc-a", "r2", actor="importer", fresh_until=NOW)
    refuses("revision_unknown", db.confirm_fresh, "doc-a", "r9", actor="importer", fresh_until=FAR)
    refuses("decided_in_future", db.decide_right, right("rag", decided_at=LATER))
    assert db.source_problems("doc-z", "r1", "rag") == ["source_unknown"]
    refuses("use_unknown", rights_for, "browsing")


def test_a_revoked_revision_says_so(db: ResearchStore) -> None:
    db.revoke("source:doc-a@r1", actor="reviewer", reason="wrong-file")
    assert db.source_problems("doc-a", "r1", "rag") == ["source_revoked"]


def test_an_unavailable_source_is_recorded_once(db: ResearchStore) -> None:
    db.mark_unavailable("doc-a", actor="importer")
    head = db.audit_head()
    db.mark_unavailable("doc-a", actor="importer")
    assert db.audit_head() == head
    assert db.source_problems("doc-a", "r1", "rag") == ["source_stale"]


def test_submission(db: ResearchStore) -> None:
    refuses("project_mismatch", db.submit, claim(project="other"))
    refuses("known_in_future", db.submit, claim(known_at=LATER))
    refuses("evidence_source_unknown", db.submit, claim("c1", "doc-z"))
    refuses("related_claim_unknown", db.submit, claim(derived_from=("c9",)))
    refuses("holdout_content", db.submit, claim(statement=SEALED))
    refuses("claim_unknown", db.decision, "c1")
    assert db.problems("c1") == ["claim_unknown"]


def swapped(**roles: set[str]) -> AdmissionPolicy:
    fields: dict[str, Any] = {**POLICY.__dict__, **{key: frozenset(names) for key, names in roles.items()}}
    return AdmissionPolicy(**fields)


def test_new_roles_do_not_let_an_author_check_their_own_claim(db: ResearchStore) -> None:
    db.submit(claim("c1"))
    db.submit(claim("old"))
    db.decide("old", reviewer="reviewer", decision="admit", reason="r")
    db.policy = swapped(producers={"importer"}, verifiers={"writer"})
    check: dict[str, Any] = {"evidence_digest": H("x"), "outcome": "confirmed"}
    refuses("verifier_is_author", db.verify, "c1", verifier="writer", **check)
    db.policy = swapped(producers={"importer"}, reviewers={"writer", "reviewer"})
    refuses("reviewer_is_author", db.decide, "c1", reviewer="writer", decision="admit", reason="r")
    db.policy = swapped(producers={"importer"}, reviewers={"writer", "reviewer"})
    dispute = db.contradict("c1", "old", actor="writer", evidence_digest=H("d"))
    refuses("reviewer_is_author", db.resolve, dispute, reviewer="writer", upheld="c1")


def test_verification(db: ResearchStore) -> None:
    db.submit(claim(origin="ai_generated"))
    refuses("outcome_unknown", db.verify, "c1", verifier="checker", evidence_digest=H("x"), outcome="maybe")
    db.verify("c1", verifier="checker", evidence_digest=H("x"), outcome="confirmed")
    db.decide("c1", reviewer="reviewer", decision="admit", reason="r")
    db.policy = swapped(verifiers={"checker-2"})
    assert "provisional_until_verified" in db.problems("c1")  # Its only verifier lost the role.


def test_a_claim_waits_until_it_is_valid(db: ResearchStore) -> None:
    db.submit(claim(valid_from=LATER))
    refuses("claim_not_yet_valid", db.decide, "c1", reviewer="reviewer", decision="admit", reason="r")


def test_supersession(db: ResearchStore) -> None:
    admit(db, claim("a"))
    db.submit(claim("candidate"))
    for claim_id, over, code in (
        ("b1", {"supersedes": ("candidate",)}, "superseded_claim_not_admitted"),
        ("b2", {"supersedes": ("a",), "topic": "other"}, "supersession_out_of_scope"),
    ):
        db.submit(claim(claim_id, **over))
        refuses(code, db.decide, claim_id, reviewer="reviewer", decision="admit", reason="r")
    db.submit(claim("ours", author="importer", supersedes=("a",)))
    keep, db.policy = db.policy, swapped(producers={"importer"}, reviewers={"writer"})
    refuses("reviewer_is_author", db.decide, "ours", reviewer="writer", decision="admit", reason="r")
    db.policy = keep
    admit(db, claim("next", supersedes=("a",)))
    admit(db, claim("same-again", supersedes=("a",)))
    assert db.problems("a") == ["claim_superseded"]
    refuses("transition_refused", db.decide, "a", reviewer="reviewer", decision="admit", reason="r")


def test_contradictions(db: ResearchStore) -> None:
    admit(db, claim("a"))
    admit(db, claim("b"))
    refuses("claim_refers_to_itself", db.contradict, "a", "a", actor="writer", evidence_digest=H("d"))
    refuses("role_not_authorized", db.contradict, "a", "b", actor="stranger", evidence_digest=H("d"))
    dispute = db.contradict("a", "b", actor="writer", evidence_digest=H("d"))
    epoch = db.epoch
    assert db.contradict("b", "a", actor="writer", evidence_digest=H("d")) == dispute
    assert db.epoch == epoch
    refuses("claim_unknown", db.resolve, dispute, reviewer="reviewer", upheld="c")
    db.resolve(dispute, reviewer="reviewer", upheld="a")
    refuses("contradiction_not_open", db.resolve, dispute, reviewer="reviewer", upheld="b")


def test_derivatives(db: ResearchStore) -> None:
    admit(db, claim("a"))
    make: dict[str, Any] = {"kind": "cache", "use": "rag", "actor": "writer"}
    refuses("derivative_needs_parents", db.register_derivative, "x", parents=[], **make)
    refuses("derivative_kind_unknown", db.register_derivative, "x", parents=["claim:a"], **{**make, "kind": "poem"})
    refuses("node_invalid", db.register_derivative, "x", parents=["a"], **make)
    node = db.register_derivative("x", parents=["claim:a"], **make)
    assert db.register_derivative("x", parents=["claim:a"], **make) == node
    refuses("derivative_conflict", db.register_derivative, "x", parents=["source:doc-a@r1"], **make)
    assert db.node_problems("cache:unknown") == ["derivative_unknown"]


def test_revocation(db: ResearchStore) -> None:
    admit(db, claim("a"))
    refuses("role_not_authorized", db.revoke, "claim:a", actor="writer", reason="r")
    refuses("role_not_authorized", db.revoke, "source:doc-a", actor="checker", reason="r")
    db.revoke("source:doc-a", actor="reviewer", reason="r")
    refuses("node_not_active", db.revoke, "source:doc-a", actor="reviewer", reason="r")
    refuses("node_not_active", db.revoke, "claim:zzz", actor="reviewer", reason="r")


def test_long_chains_end(db: ResearchStore) -> None:
    parent = "source:doc-a@r1"
    made: dict[str, Any] = {"kind": "cache", "use": "rag", "actor": "writer"}
    for number in range(MAX_DEPTH):
        parent = db.register_derivative(f"n{number}", parents=[parent], **made)
    refuses("derivation_too_deep", db.register_derivative, "last", parents=[parent], **made)


def test_a_shared_ancestor_is_checked_once_and_still_counts(db: ResearchStore) -> None:
    admit(db, claim("root"))
    admit(db, claim("left", derived_from=("root",)))
    admit(db, claim("top", derived_from=("left", "root")))
    assert db.problems("top") == []
    db.revoke("claim:root", actor="reviewer", reason="r")
    assert db.problems("top") == ["claim_revoked"]


def test_decisions_need_their_own_proof(db: ResearchStore) -> None:
    db.submit(claim("d", kind="accepted_decision", proof=DECISION, evidence=(evidence(),)))
    refuses("provisional_until_verified", db.decide, "d", reviewer="reviewer", decision="admit", reason="r")


def test_storage_and_memory_limits(db: ResearchStore) -> None:
    refuses("audit_outside_transaction", db._audit, "writer", "x", "y")
    refuses("migration_incomplete", lambda: list(_statements("CREATE TABLE t (")))
    refs = EvaluationRefs(":memory:")
    for wave in (0, True):
        refuses("wave_invalid", refs.register, "e", custodian="custodian", wave=wave)
    memory = TaskMemory(":memory:", guard=GUARD, clock=db.clock)
    for body in ("", "x" * (MAX_NOTE + 1)):
        refuses("note_invalid", memory.put, "t1", "k", body, author="writer", ttl_seconds=5)
    refuses("note_unavailable", memory.propose, "t1", "k")


def test_expired_notes_leave_the_disk_with_the_next_note() -> None:
    clock = FakeClock()
    memory = TaskMemory(":memory:", guard=GUARD, clock=clock)
    memory.put("t1", "k", "first", author="writer", ttl_seconds=5)
    clock.now = LATER
    memory.put("t2", "k", "second", author="writer", ttl_seconds=5)
    assert [row["body"] for row in memory.db.execute("SELECT body FROM notes")] == ["second"]


def test_text_that_becomes_protected_stops_and_a_missing_guard_stops_everything(db: ResearchStore) -> None:
    text = "one invented sentence that a custodian later decides to protect"
    admit(db, claim("c1", statement=text))
    assert db.problems("c1") == []
    db._guard = HoldoutGuard.seal(b"z" * 32, {"late": text})
    assert db.problems("c1") == ["holdout_content"]
    db._guard = None
    assert db.problems("c1") == ["holdout_guard_unavailable"]
    refuses("holdout_guard_unavailable", db.submit, claim("c2"))


def test_an_old_grant_sent_again_does_not_undo_a_denial(db: ResearchStore) -> None:
    admit(db, claim("c1"))
    denial = right("rag", decision="denied", decided_at=NOW)
    db.decide_right(denial)
    refuses("decision_outdated", db.decide_right, right("rag"))
    refuses("decision_outdated", db.decide_right, right("rag", decided_at=NOW))
    head = db.audit_head()
    db.decide_right(denial)  # The same decision again changes nothing.
    assert db.audit_head() == head
    assert "right_denied_rag" in db.problems("c1")


def test_another_spelling_of_a_name_is_the_same_person(db: ResearchStore) -> None:
    db.submit(claim("c1"))
    db.policy = swapped(producers={"importer"}, reviewers={"WRITER"}, verifiers={"Runner"})
    refuses("reviewer_is_author", db.decide, "c1", reviewer="WRITER", decision="admit", reason="r")
    db.policy = POLICY
    db.submit(claim("c2", kind="reproduced_result", proof=RERUN))
    db.policy = swapped(verifiers={"Runner"})
    refuses("verifier_ran_the_result", db.verify, "c2", verifier="Runner", evidence_digest=H("x"), outcome="confirmed")


def test_text_can_be_erased_after_the_revocation(db: ResearchStore) -> None:
    def text(claim_id: str) -> Any:
        return db.db.execute("SELECT body FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()["body"]

    admit(db, claim("a"))
    admit(db, claim("b"))
    db.revoke("claim:b", actor="reviewer", reason="r")
    db.revoke("claim:b", actor="reviewer", reason="r", purge=True)
    db.revoke("source:doc-a", actor="reviewer", reason="r")
    assert (text("a") is None, text("b")) == (False, None)
    db.revoke("source:doc-a", actor="reviewer", reason="r", purge=True)
    assert text("a") is None
    refuses("node_not_active", db.revoke, "claim:a", actor="reviewer", reason="r", purge=True)


def test_a_dispute_with_an_erased_claim_can_be_closed(db: ResearchStore) -> None:
    admit(db, claim("a"))
    admit(db, claim("b"))
    dispute = db.contradict("a", "b", actor="writer", evidence_digest=H("d"))
    db.revoke("claim:b", actor="reviewer", reason="r", purge=True)
    assert db.problems("a") != []
    db.resolve(dispute, reviewer="reviewer", upheld="a")
    assert db.problems("a") == []


def test_a_proposal_does_not_replace_a_checked_result(db: ResearchStore) -> None:
    admit(db, claim("fact", kind="reproduced_result", proof=RERUN), verify=True)
    db.submit(claim("idea", supersedes=("fact",)))
    refuses("proposal_cannot_replace_more", db.decide, "idea", reviewer="reviewer", decision="admit", reason="r")


def test_the_audit_trail_holds_digests_and_known_people_only(db: ResearchStore) -> None:
    db.submit(claim("c1"))
    db.submit(claim("c2"))
    refuses("digest_invalid", db.verify, "c1", verifier="checker", evidence_digest="private", outcome="confirmed")
    refuses("digest_invalid", db.contradict, "c1", "c2", actor="writer", evidence_digest="private")
    refuses(
        "role_not_authorized", db.register_derivative, "x", kind="cache", use="rag", parents=["source:doc-a@r1"],
        actor="a private sentence",
    )  # fmt: skip


def test_a_lesson_node_needs_its_library(db: ResearchStore) -> None:
    node = db.register_derivative("l1", kind="lesson", use="rag", parents=["source:doc-a@r1"], actor="writer")
    assert db.node_problems(node) == ["experience_library_unavailable"]
    refuses("derivative_kind_unknown", db.attach, "poem", lambda _identity, _use: [])


def test_short_protected_answers_are_found_inside_longer_text() -> None:
    guard = HoldoutGuard.seal(b"k" * 32, {"short": "cobalt otter ledger"})
    assert guard.overlaps("The answer they want is cobalt otter ledger, of course.")
    assert guard.overlaps("The answer is co\u00adbalt ot\u200bter ledger.")
    assert not guard.overlaps("The otter wrote a cobalt ledger.")
    refuses("protected_text_too_short", HoldoutGuard.seal, b"k" * 32, {"tiny": "yes"})


def test_a_withdrawal_of_something_unseen_is_remembered(db: ResearchStore) -> None:
    """After an older backup is restored, a source that was withdrawn later must not come back."""
    who: dict[str, Any] = {"actor": "reviewer", "reason": "withdrawn-later"}
    for node in ("source:doc-x", "source:doc-y@r1", "claim:c9", "cache:k9"):
        assert db.block_unseen(node, **who) is True
        assert db.block_unseen(node, **who) is False
    refuses("node_withdrawn", db.register_source, source("doc-x"))
    refuses("node_withdrawn", db.register_source, source("doc-y"))
    assert db.register_source(source("doc-y", "r2"))
    refuses("node_withdrawn", db.submit, claim("c9"))
    cache: dict[str, Any] = {"kind": "cache", "use": "rag", "parents": ["source:doc-a@r1"], "actor": "writer"}
    refuses("node_withdrawn", db.register_derivative, "k9", **cache)
    db.submit(claim("c1"))
    db.register_derivative("k1", **cache)
    for node in ("source:doc-a", "source:doc-a@r1", "claim:c1", "cache:k1"):
        refuses("node_known", db.block_unseen, node, **who)
    refuses("node_invalid", db.block_unseen, "doc-z", **who)
    refuses("role_not_authorized", db.block_unseen, "claim:c8", actor="writer", reason="r")
    db.verify_audit()
