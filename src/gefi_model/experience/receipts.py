"""Pinned reader for the product's replay and repair receipts.

Source: GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205, platform/ci/intelligence/repair/history.py.
The product code is not imported. The same rules are applied here, and tests compare both on the product's own receipt.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal

from gefi_model.canonical import digest
from gefi_model.contracts import ExecutionReceipt, Integration, ReviewReceipt
from gefi_model.errors import ContractError
from gefi_model.knowledge.policy import require
from gefi_model.paths import normalize_path

REPLAY = "gefi.ci-intel.regression-replay.v1"
REPAIR = "gefi.ci-intel.repair-receipt.v1"
CAUSES = frozenset({"module_resolution", "fixture_mismatch", "configuration", "dependency", "timing", "data_contract"})
_SHA, _DIGEST = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[a-zA-Z][a-zA-Z0-9_.:-]{0,95}")
_TARGET = {"lane", "check", "assertion", "path", "symbol"}
_COUNTS = {"collected", "passed", "failed", "skipped"}

ReplayState = Literal["passed", "failed", "incomplete"]
RepairState = Literal["proposed_fix", "merged_fix", "unsuccessful_repair", "independently_reproduced_correction"]


@dataclass(frozen=True)
class Replay:
    """One recorded test run. `comparable` holds what two runs must share before they can be compared."""

    digest: str
    target: dict[str, str]
    revision: str
    fixture_sha256: str
    environment_sha256: str
    evidence_sha256: str
    executor: str
    state: ReplayState

    @property
    def comparable(self) -> tuple[str, str, str]:
        return digest(self.target), self.fixture_sha256, self.environment_sha256


@dataclass(frozen=True)
class Repair:
    digest: str
    author: str
    reviewer: str | None
    candidate_revision: str
    before: Replay
    after: Replay | None
    merged: bool
    cause: str | None
    state: RepairState
    components: frozenset[str]

    @property
    def people(self) -> frozenset[str]:
        """Everyone who wrote, ran or reviewed this repair, in lower case."""
        runs = [run.executor for run in (self.before, self.after) if run]
        return frozenset(name.casefold() for name in (self.author, self.reviewer, *runs) if name)


def _is(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def seal(schema: str, body: dict[str, Any]) -> dict[str, Any]:
    value = {"schema": schema, **body}
    return {**value, "receipt_sha256": digest(value)}


def _open(receipt: Any, schema: str, names: set[str]) -> dict[str, Any]:
    require(
        isinstance(receipt, dict)
        and set(receipt) == names | {"schema", "receipt_sha256"}
        and receipt["schema"] == schema,
        "receipt_invalid",
    )
    body = {key: value for key, value in receipt.items() if key not in ("schema", "receipt_sha256")}
    try:
        require(receipt == seal(schema, body), "receipt_digest_mismatch")
    except ContractError:
        require(False, "receipt_invalid")
    return body


def _check_target(target: Any) -> None:
    require(isinstance(target, dict) and set(target) == _TARGET, "receipt_invalid")
    require(all(_is(_KEY, target[key]) for key in _TARGET - {"path"}), "receipt_invalid")
    path = target["path"]
    require(isinstance(path, str) and path.startswith("platform/"), "receipt_invalid")
    try:
        normalize_path(path)
    except ContractError:
        require(False, "receipt_invalid")


def read_replay(receipt: Any) -> Replay:
    """Check one replay receipt. The state is computed again from the counts, not believed."""
    body = _open(
        receipt,
        REPLAY,
        {*("target", "revision", "fixture_sha256", "environment_sha256", "evidence_sha256"), "executor", "counts"}
        | {"state"},
    )
    _check_target(body["target"])
    require(_is(_SHA, body["revision"]) and _is(_KEY, body["executor"]), "receipt_invalid")
    digests = ("fixture_sha256", "environment_sha256", "evidence_sha256")
    require(all(_is(_DIGEST, body[key]) for key in digests), "receipt_invalid")
    counts = body["counts"]
    require(isinstance(counts, dict) and set(counts) == _COUNTS, "receipt_invalid")
    require(all(type(n) is int and n >= 0 for n in counts.values()), "receipt_invalid")
    require(counts["collected"] == counts["passed"] + counts["failed"] + counts["skipped"], "receipt_invalid")
    state = replay_state(counts)
    require(body["state"] == state, "receipt_state_invalid")
    kept = {key: body[key] for key in ("target", "revision", *digests, "executor")}
    return Replay(digest=receipt["receipt_sha256"], state=state, **kept)


def replay_state(counts: dict[str, int]) -> ReplayState:
    if counts["failed"]:
        return "failed"
    return "passed" if counts["passed"] and not counts["skipped"] else "incomplete"


def read_repair(receipt: Any) -> Repair:
    """Check one repair receipt with both of its replays, and compute its state again."""
    names = {"target", "candidate_revision", "author", "before", "after", "merge", "cause", "reviewer", "state"}
    body = _open(receipt, REPAIR, names)
    before = read_replay(body["before"])
    after = None if body["after"] is None else read_replay(body["after"])
    author, reviewer, merge, cause = (body[key] for key in ("author", "reviewer", "merge", "cause"))
    candidate = body["candidate_revision"]
    require(body["target"] == before.target and before.state == "failed", "receipt_invalid")
    require(_is(_SHA, candidate) and candidate != before.revision and _is(_KEY, author), "receipt_invalid")
    revisions, components = {candidate}, {before.digest, before.evidence_sha256, *before.comparable[1:]}
    if merge is not None:
        require(
            isinstance(merge, dict)
            and set(merge) == {"pull_request", "revision", "record_sha256"}
            and type(merge["pull_request"]) is int
            and merge["pull_request"] > 0
            and _is(_SHA, merge["revision"])
            and merge["revision"] != before.revision
            and _is(_DIGEST, merge["record_sha256"]),
            "receipt_invalid",
        )
        revisions.add(merge["revision"])
        components.add(merge["record_sha256"])
    state: RepairState = "merged_fix" if merge else "proposed_fix"
    if after is not None:
        require(after.revision in revisions and after.comparable == before.comparable, "receipt_not_comparable")
        components |= {after.digest, after.evidence_sha256}
        if after.state == "failed":
            state = "unsuccessful_repair"
        elif (
            after.state == "passed"
            and reviewer is not None
            and (merge is None or after.revision == merge["revision"])
            and author not in (before.executor, after.executor)
        ):
            state = "independently_reproduced_correction"
    require(reviewer is None or (_is(_KEY, reviewer) and reviewer != author), "receipt_invalid")
    if cause is not None:
        require(
            reviewer is not None
            and isinstance(cause, dict)
            and set(cause) == {"category", "evidence_sha256"}
            and isinstance(cause["category"], str)
            and cause["category"] in CAUSES
            and _is(_DIGEST, cause["evidence_sha256"]),
            "receipt_invalid",
        )
        components.add(cause["evidence_sha256"])
    require(body["state"] == state, "receipt_state_invalid")
    return Repair(
        digest=receipt["receipt_sha256"],
        author=author,
        reviewer=reviewer,
        candidate_revision=candidate,
        before=before,
        after=after,
        merged=merge is not None,
        cause=cause["category"] if cause else None,
        state=state,
        components=frozenset(components),
    )


def _replay_of(run: ExecutionReceipt, target: dict[str, str], revision: str) -> dict[str, Any]:
    outcomes: Counter[str] = Counter("skipped" if t.outcome == "not_run" else t.outcome for t in run.tests)
    counts = {key: outcomes[key] for key in ("passed", "failed", "skipped")}
    counts["collected"] = len(run.tests)
    toolchain = sorted((t.to_wire() for t in run.toolchain), key=digest)
    body = {
        "target": target,
        "revision": revision,
        "fixture_sha256": run.candidate.test_manifest_digest,
        "environment_sha256": digest([toolchain, run.isolation.to_wire()]),
        "evidence_sha256": run.digest(),
        "executor": run.actor.id,
        "counts": counts,
        "state": replay_state(counts),
    }
    return seal(REPLAY, body)


def from_model_receipts(
    *,
    baseline: ExecutionReceipt,
    execution: ExecutionReceipt,
    review: ReviewReceipt,
    replay: ExecutionReceipt,
    target: dict[str, str],
    fixing_revision: str,
    cause: dict[str, str] | None,
) -> tuple[dict[str, Any], Integration]:
    """Turn this repository's own receipts into a product repair receipt.

    `fixing_revision` is the commit whose tree is the base plus the candidate patch. The caller must have checked that
    against Git. The result is a mock if any part of the evidence is.
    """
    require(baseline.purpose == "baseline" and replay.purpose == "replay", "receipt_purpose_wrong")
    require(execution.purpose == "candidate", "receipt_purpose_wrong")
    require(review.kind == "independent_replay" and review.verdict == "approved", "review_not_approved")
    same = execution.candidate == review.candidate == replay.candidate
    base = (baseline.candidate.repo, baseline.candidate.base_sha, baseline.candidate.test_manifest_digest)
    mine = (review.candidate.repo, review.candidate.base_sha, review.candidate.test_manifest_digest)
    require(same and base == mine, "receipt_candidate_mismatch")
    require(
        review.execution_receipt_digest == execution.digest() and review.replay_receipt_digest == replay.digest(),
        "receipt_digest_mismatch",
    )
    require(review.proposer == execution.actor and review.reviewer == replay.actor, "receipt_actor_mismatch")
    before = _replay_of(baseline, target, baseline.candidate.base_sha)
    after = _replay_of(replay, target, fixing_revision)
    author = execution.actor.id
    reproduced = after["state"] == "passed" and author not in (before["executor"], after["executor"])
    failed = after["state"] == "failed"
    body = {
        "target": target,
        "candidate_revision": fixing_revision,
        "author": author,
        "before": before,
        "after": after,
        "merge": None,
        "cause": cause,
        "reviewer": review.reviewer.id,
        "state": "independently_reproduced_correction"
        if reproduced
        else "unsuccessful_repair"
        if failed
        else "proposed_fix",
    }
    receipt = seal(REPAIR, body)
    read_repair(receipt)
    parts = (baseline, execution, review, replay)
    real = all(part.integration is Integration.INTEGRATED for part in parts)
    return receipt, Integration.INTEGRATED if real else Integration.MOCK
