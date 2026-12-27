"""Freshness, lifecycle, conflicts, duplicates, separation and the graph (issues #4, #8, #21)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from knowledge_support import (
    DECISION,
    FAR,
    LATER,
    PAST,
    POLICY,
    FakeClock,
    H,
    admit,
    claim,
    granted,
    refuses,
    right,
    source,
    store,
)

from gefi_model.knowledge.encryption import encryption
from gefi_model.knowledge.policy import Refused
from gefi_model.knowledge.status import (
    conflicts,
    duplicates,
    freshness,
    graph,
    lifecycle,
    release_terms,
    report,
    separation,
)

NOW = "2026-01-10T00:00:00Z"


def test_freshness_of_each_source() -> None:
    db = store()
    for name, until in (("a", FAR), ("b", "2026-01-12T00:00:00Z"), ("c", NOW), ("d", FAR)):
        db.register_source(source(name, fresh_until=until))
    db.revoke("source:d", actor="rights-officer", reason="withdrawn")
    assert freshness(db) == {"a": "fresh", "b": "due_soon", "c": "stale", "d": "revoked"}


def test_a_recorded_state_is_not_permission() -> None:
    clock = FakeClock()
    db = store(clock=clock)
    granted(db)
    admit(db, claim())
    db.submit(claim("c2"))
    assert lifecycle(db)["c1"] == {"recorded": "admitted", "usable": True, "problems": []}
    assert lifecycle(db)["c2"]["problems"] == ["claim_candidate"]
    clock.now = "2027-06-01T00:00:00Z"
    late = lifecycle(db)["c1"]
    assert late["recorded"] == "admitted"
    assert not late["usable"]


@pytest.mark.parametrize(
    ("over", "wanted"),
    [
        ({"valid_from": LATER}, "not_the_same_time"),
        ({"kind": "accepted_decision", "proof": DECISION}, "decision_challenged"),
        (
            {
                "kind": "implementation_fact",
                "proof": {
                    "type": "git",
                    "repo": "GenerativeFinance/gefi",
                    "commit_sha": "a" * 40,
                    "path": "a.py",
                    "blob_sha": "b" * 40,
                },
            },
            "weaker_kind",
        ),
        ({}, "same_standing"),
    ],
)
def test_conflicts_are_classified_and_stay_open(over: dict[str, Any], wanted: str) -> None:
    db = store()
    granted(db)
    first = {"expires_at": LATER} if wanted == "not_the_same_time" else {}
    db.submit(claim("c1", **first))
    db.submit(claim("c2", **over))
    db.contradict("c1", "c2", actor="checker", evidence_digest=H("why"))
    (found,) = conflicts(db)
    assert found["class"] == wanted
    assert report(db)["conflicts"] == {wanted: 1}
    assert len(conflicts(db)) == 1


def test_a_conflict_about_an_old_revision_says_so() -> None:
    db = store()
    granted(db)
    db.submit(claim("c1"))
    db.submit(claim("c2"))
    db.contradict("c1", "c2", actor="checker", evidence_digest=H("why"))
    db.register_source(source(revision="r2"))
    assert conflicts(db)[0]["next"] == "read_the_current_revision_again"


def test_duplicates_are_reported_and_not_merged() -> None:
    db = store()
    db.register_source(source("a", content_sha256=H("same")))
    db.register_source(source("b", content_sha256=H("same")))
    db.register_source(source("c"))
    db.submit(claim("c1", "a", statement="Keep the index."))
    db.submit(claim("c2", "c", statement="keep  the INDEX."))
    assert duplicates(db) == {"sources": [["a", "b"]], "claims": [["c1", "c2"]]}
    assert report(db)["claims_recorded"] == {"candidate": 2}


def test_the_graph_carries_permission_and_no_text() -> None:
    db = store()
    granted(db)
    admit(db, claim("c1"))
    db.submit(claim("c2", derived_from=("c1",)))
    db.register_derivative("k1", kind="cache", use="rag", parents=["claim:c1"], actor="writer")
    before = graph(db)
    assert ["rests_on", "cache:k1", "claim:c1"] in before["edges"]
    assert "Synthetic" not in str(before)
    db.revoke("source:doc-a", actor="rights-officer", reason="withdrawn")
    after = graph(db)
    assert after["epoch"] > before["epoch"]
    assert not any(node["usable"] for node in after["nodes"])


def test_systems_stay_apart(tmp_path: Path) -> None:
    store(tmp_path / "research.db").close()
    assert separation(tmp_path) == {"systems": {"research.db": "research"}, "problems": []}
    (tmp_path / "odd.db").write_bytes(b"x")
    copy = tmp_path / "evaluation.db"
    raw = bytearray((tmp_path / "research.db").read_bytes())
    raw[68:72] = (0x47460005).to_bytes(4, "big")
    copy.write_bytes(raw)
    copy.chmod(0o644)
    assert separation(tmp_path)["problems"] == [
        "evaluation.db:evaluation_beside_research",
        "evaluation.db:readable_by_others",
        "odd.db:not_a_store",
    ]


def _system(root: Path, device: Path, uuid: str | None, fstype: str) -> dict[str, Path]:
    """A /proc and /sys as Linux shows them, for the device that holds the test directory."""
    number = device.stat().st_dev
    block = root / "sys" / "dev" / "block" / f"{number >> 8 & 0xFFF}:{(number & 0xFF) | (number >> 12 & 0xFFF00)}"
    (block / "dm").mkdir(parents=True)
    (block / "slaves").mkdir()
    if uuid:
        (block / "dm" / "uuid").write_text(uuid)
    (root / "proc" / "self").mkdir(parents=True)
    (root / "proc" / "self" / "mountinfo").write_text(f"1 0 0:1 / / rw - {fstype} none rw\n")
    return {"proc": root / "proc", "sys": root / "sys"}


@pytest.mark.parametrize(
    ("uuid", "fstype", "wanted"),
    [
        ("CRYPT-LUKS2-1", "ext4", "volume"),
        ("LVM-1", "ext4", "not_shown"),
        (None, "fuse.gocryptfs", "filesystem"),
        (None, "ext4", "not_shown"),
    ],
)
def test_encryption_is_shown_or_not(tmp_path: Path, uuid: str | None, fstype: str, wanted: str) -> None:
    state = tmp_path / "state"
    state.mkdir()
    assert encryption(state, POLICY, now=NOW, **_system(tmp_path / "os", state, uuid, fstype)) == wanted


def test_only_a_rights_officer_can_attest(tmp_path: Path) -> None:
    where = _system(tmp_path / "os", tmp_path, None, "ext4")

    def attest(by: str, until: str = FAR) -> str:
        (tmp_path / "encryption.json").write_text(
            f'{{"method": "filevault", "attested_by": "{by}", "expires_at": "{until}"}}'
        )
        return encryption(tmp_path, POLICY, now=NOW, **where)

    assert attest("rights-officer") == "attested"
    refuses("role_not_authorized", attest, "writer")
    refuses("attestation_expired", attest, "rights-officer", PAST)
    (tmp_path / "encryption.json").write_text("{}")
    with pytest.raises(Refused, match="attestation"):
        encryption(tmp_path, POLICY, now=NOW, **where)


def test_release_terms_follow_the_shortest_right_and_a_withdrawal() -> None:
    db = store()
    granted(db)
    terms = release_terms(db, "doc-a", "r1")
    assert (terms["known_at"], terms["fresh_until"], terms["read_until"]) == (PAST, FAR, FAR)
    assert (terms["workspace"], terms["withdrawn_at"], terms["problems"]) == (None, None, [])
    soon = "2026-01-20T00:00:00Z"
    db.decide_right(right("rag", decided_at=NOW, expires_at=soon))
    assert release_terms(db, "doc-a", "r1")["read_until"] == soon
    db.decide_right(right("rag", decided_at=NOW, decision="denied"))
    denied = release_terms(db, "doc-a", "r1")
    assert (denied["read_until"], denied["problems"]) == (None, ["right_denied_rag"])
    db.revoke("source:doc-a", actor="rights-officer", reason="withdrawn")
    assert release_terms(db, "doc-a", "r1")["withdrawn_at"] == NOW
    refuses("source_unknown", release_terms, db, "doc-a", "r9")
    db.register_source(source("doc-b"))
    assert release_terms(db, "doc-b", "r1")["read_until"] is None
