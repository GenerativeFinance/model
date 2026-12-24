"""Synthetic people, sources and claims shared by the knowledge, drive, experience and adaptation tests."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest

from gefi_model.canonical import digest
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.contracts import (
    AdmissionDecision,
    Claim,
    ClaimEvidence,
    Right,
    RightsDecision,
    SourceRevision,
)
from gefi_model.knowledge.contracts import SourceLocator as Locator
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.knowledge.policy import AdmissionPolicy
from gefi_model.knowledge.research import ResearchStore

PAST, NOW = "2026-01-01T00:00:00Z", "2026-01-10T00:00:00Z"
LATER, FAR = "2026-02-01T00:00:00Z", "2027-01-01T00:00:00Z"
READ = ("storage", "index", "rag")
H = digest  # short name used throughout the vectors
SEALED = "the sealed question asks which covenant breaks first when revenue falls by a third"


class FakeClock:
    def __init__(self, now: str = NOW) -> None:
        self.now = now

    def __call__(self) -> str:
        return self.now


POLICY = AdmissionPolicy(
    "gefi",
    "p1",
    producers=frozenset({"writer", "importer"}),
    verifiers=frozenset({"checker"}),
    reviewers=frozenset({"reviewer", "reviewer-2"}),
    rights_officers=frozenset({"rights-officer"}),
)
GUARD = HoldoutGuard.seal(
    b"k" * 32, {"eval-1": SEALED}, families={"eval-1": "sealed-family"}, digests=[H("sealed-digest")]
)


def refuses(code: str, call: Callable[..., object], *args: Any, **kwargs: Any) -> None:
    with pytest.raises(GefiModelError) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code


def source(source_id: str = "doc-a", revision: str = "r1", **over: Any) -> SourceRevision:
    fields: dict[str, Any] = {
        "source_id": source_id,
        "system": "fixture",
        "alias": "Synthetic note",
        "revision": revision,
        "content_sha256": digest([source_id, revision]),
        "observed_at": PAST,
        "fresh_until": FAR,
        "registered_by": "importer",
    }
    return SourceRevision(**{**fields, **over})


def right(kind: str, source_id: str = "doc-a", revision: str = "r1", **over: Any) -> RightsDecision:
    fields: dict[str, Any] = {
        "source_id": source_id,
        "revision": revision,
        "right": Right(kind),
        "decision": "granted",
        "basis": "owner_statement",
        "basis_digest": H("basis"),
        "decided_by": "rights-officer",
        "decided_at": PAST,
        "expires_at": FAR,
    }
    return RightsDecision(**{**fields, **over})


def evidence(source_id: str = "doc-a", revision: str = "r1") -> ClaimEvidence:
    return ClaimEvidence(
        source_id=source_id,
        revision=revision,
        locator=Locator(kind="heading", value="intro"),
        quote_sha256=H("quote"),
        stance="supports",
    )


def claim_fields(claim_id: str = "c1", source_id: str = "doc-a", revision: str = "r1", **over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "claim_id": claim_id,
        "statement": f"Synthetic statement {claim_id}.",
        "kind": "research_proposal",
        "origin": "human",
        "author": "writer",
        "project": "gefi",
        "topic": "retrieval",
        "known_at": PAST,
        "valid_from": PAST,
        "expires_at": FAR,
        "confidence": {"level": "low", "rationale": "One synthetic source."},
        "evidence": (evidence(source_id, revision),),
    }
    return {**fields, **over}


def claim(*args: Any, **over: Any) -> Claim:
    return Claim.model_validate(claim_fields(*args, **over), strict=False)


DECISION = {"type": "decision", "authority": "owner", "record_digest": H("adr"), "decided_at": PAST}
GIT = {"type": "git", "repo": "GenerativeFinance/gefi", "commit_sha": "a" * 40, "path": "a.py", "blob_sha": "b" * 40}
RERUN = {"type": "reproduction", "executor": "runner", "receipt_digest": H("receipt")}


def store(
    path: Path | str = ":memory:",
    clock: FakeClock | None = None,
    policy: AdmissionPolicy = POLICY,
    guard: HoldoutGuard | None = GUARD,
) -> ResearchStore:
    return ResearchStore(path, policy, guard=guard, clock=clock or FakeClock())


def granted(
    db: ResearchStore, source_id: str = "doc-a", revision: str = "r1", kinds: Iterable[str] = READ, **over: Any
) -> None:
    db.register_source(source(source_id, revision))
    for kind in kinds:
        db.decide_right(right(kind, source_id, revision, **over))


def admit(db: ResearchStore, item: Claim, *, reviewer: str = "reviewer", verify: bool = False) -> AdmissionDecision:
    db.submit(item)
    if verify:
        db.verify(item.claim_id, verifier="checker", evidence_digest=H("check"), outcome="confirmed")
    return db.decide(item.claim_id, reviewer=reviewer, decision="admit", reason="Checked against the source.")
