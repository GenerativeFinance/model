"""The pinned receipt reader. The fixtures were produced by the product's own code from synthetic inputs."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from factories import candidate, execution, rebuild, review
from knowledge_support import refuses

from gefi_model.contracts import ExecutionReceipt
from gefi_model.contracts.common import Integration, Principal, TestOutcome
from gefi_model.errors import ContractError, GefiModelError
from gefi_model.experience.receipts import REPAIR, REPLAY, from_model_receipts, read_repair, read_replay, seal

RECEIPTS: dict[str, Any] = json.loads((Path(__file__).parent / "fixtures" / "product-receipts.json").read_text())
CLONE = os.environ.get("GEFI_MODEL_PRODUCT_REPO")


def resealed(receipt: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """A receipt with a correct digest over changed content."""
    body = {k: v for k, v in receipt.items() if k not in ("schema", "receipt_sha256")}
    return seal(receipt["schema"], {**body, **changes})


@pytest.mark.parametrize("name", sorted(RECEIPTS))
def test_product_receipts_are_read_with_the_products_state_and_digest(name: str) -> None:
    repair = read_repair(RECEIPTS[name])
    assert (repair.state, repair.digest) == (RECEIPTS[name]["state"], RECEIPTS[name]["receipt_sha256"])


def test_states_cannot_be_claimed() -> None:
    for name in ("merged_only", "proposed_only", "self_run", "incomplete"):
        claimed = resealed(RECEIPTS[name], state="independently_reproduced_correction")
        refuses("receipt_state_invalid", read_repair, claimed)
    refuses("receipt_state_invalid", read_replay, resealed(RECEIPTS["reproduced"]["before"], state="passed"))


def test_any_changed_byte_is_noticed() -> None:
    changed = copy.deepcopy(RECEIPTS["reproduced"])
    changed["author"] = "someone-else"
    refuses("receipt_digest_mismatch", read_repair, changed)
    nested = copy.deepcopy(RECEIPTS["reproduced"])
    nested["after"]["counts"]["passed"] = 5
    refuses("receipt_digest_mismatch", read_repair, resealed(nested))


@pytest.mark.parametrize(
    "changes",
    [
        {"extra": 1},
        {"author": "lead"},
        {"candidate_revision": "a" * 40},
        {"candidate_revision": "main"},
        {"cause": {"category": "bad_luck", "evidence_sha256": "0" * 64}},
        {"merge": {"pull_request": True, "revision": "c" * 40, "record_sha256": "0" * 64}},
        {"reviewer": None},
        {"author": 1.5},
    ],
    ids=["extra field", "own reviewer", "same revision", "branch name", "cause", "boolean", "cause alone", "float"],
)
def test_malformed_receipts_are_refused(changes: dict[str, Any]) -> None:
    receipt = {**RECEIPTS["reproduced"], **changes}
    with contextlib.suppress(ContractError):  # A float cannot be sealed at all.
        receipt = resealed(receipt)
    refuses("receipt_invalid", read_repair, receipt)


def test_runs_that_differ_in_more_than_the_revision_are_not_compared() -> None:
    after = resealed(RECEIPTS["reproduced"]["after"], environment_sha256="0" * 64)
    refuses("receipt_not_comparable", read_repair, resealed(RECEIPTS["reproduced"], after=after))


@pytest.mark.parametrize("path", ["src/x.py", "platform/../x.py", "/platform/x.py", 7])
def test_targets_stay_inside_the_product_platform(path: object) -> None:
    before = RECEIPTS["reproduced"]["before"]
    refuses("receipt_invalid", read_replay, resealed(before, target={**before["target"], "path": path}))


@pytest.mark.requires_gefi
@pytest.mark.skipif(not CLONE, reason="GEFI_MODEL_PRODUCT_REPO is not set")
def test_the_product_agrees_at_the_pinned_commit() -> None:
    """The product's reader accepts and refuses the same receipts, including its own published one."""
    fixture = "platform/ci/intelligence/repair/fixtures/results/oracle-replay.json"
    published = json.loads((Path(str(CLONE)) / fixture).read_text())["repair"]
    assert read_repair(published).state == published["state"]
    cases = [*RECEIPTS.values(), resealed(RECEIPTS["merged_only"], state="proposed_fix"), {"schema": REPAIR}]
    code = (
        "import json,sys;sys.path.insert(0,sys.argv[1]);from intelligence.repair import history as h\n"
        "def ok(r):\n try: h.verify_repair(r); return True\n except ValueError: return False\n"
        "print(json.dumps([ok(r) for r in json.load(sys.stdin)]))"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, f"{CLONE}/platform/ci"],
        input=json.dumps(cases).encode(),
        capture_output=True,
        check=True,
    )
    mine = []
    for case in cases:
        try:
            read_repair(case)
            mine.append(True)
        except GefiModelError:
            mine.append(False)
    assert json.loads(done.stdout) == mine


# This repository's own receipts

TARGET = RECEIPTS["reproduced"]["target"]


def receipts(**over: Any) -> dict[str, Any]:
    failed = (TestOutcome(test_id="t::one", outcome="failed"),)
    passed = (TestOutcome(test_id="t::one", outcome="passed"),)
    writer, checker = Principal(kind="agent", id="writer-1"), Principal(kind="service", id="replayer")
    bound = candidate()

    def run(purpose: str, actor: Principal, tests: tuple[TestOutcome, ...]) -> ExecutionReceipt:
        ok = tests[0].outcome == "passed"
        failure = None if ok else {"code": "test_failed", "message": "Failed."}
        return execution(
            receipt_id=f"x-{purpose}",
            purpose=purpose,
            actor=actor.to_wire(),
            candidate=bound.to_wire(),
            tests=tuple(t.to_wire() for t in tests),
            status="passed" if ok else "failed",
            failure=failure,
        )

    baseline, mine = run("baseline", checker, failed), run("candidate", writer, passed)
    again = run("replay", checker, over.pop("replayed", passed))
    decision = review(
        mine,
        kind="independent_replay",
        proposer=writer.to_wire(),
        reviewer=checker.to_wire(),
        replay_receipt_digest=again.digest(),
    )
    made: dict[str, Any] = {
        "baseline": baseline,
        "execution": mine,
        "review": decision,
        "replay": again,
        "target": TARGET,
        "fixing_revision": "e" * 40,
        "cause": None,
    }
    return {**made, **over}


def test_our_own_receipts_become_a_product_receipt_and_stay_a_mock() -> None:
    receipt, integration = from_model_receipts(**receipts())
    assert read_repair(receipt).state == "independently_reproduced_correction"
    assert integration is Integration.MOCK
    assert receipt["before"]["schema"] == REPLAY


def test_our_receipts_must_belong_together() -> None:
    made = receipts()
    refuses("receipt_purpose_wrong", from_model_receipts, **{**made, "replay": made["execution"]})
    other = rebuild(made["execution"], receipt_id="x-other")
    refuses("receipt_digest_mismatch", from_model_receipts, **{**made, "execution": other})
    moved = rebuild(made["execution"], candidate=candidate(patch_digest="9" * 64).to_wire())
    refuses("receipt_candidate_mismatch", from_model_receipts, **{**made, "execution": moved})


def test_a_replay_that_failed_is_a_failed_repair() -> None:
    made = receipts(replayed=(TestOutcome(test_id="t::one", outcome="failed"),))
    receipt, _ = from_model_receipts(**made)
    assert receipt["state"] == "unsuccessful_repair"


@pytest.mark.parametrize(
    "change",
    [
        {"executor": "Not A Key"}, {"revision": "main"}, {"fixture_sha256": "x"}, {"counts": {"passed": 1}},
        {"counts": {"collected": 1, "passed": 2, "failed": -1, "skipped": 0}},
        {"counts": {"collected": 9, "passed": 1, "failed": 0, "skipped": 0}},
        {"target": {**TARGET, "check": "Not A Key"}}, {"target": {**TARGET, "extra": 1}},
    ],
)  # fmt: skip
def test_malformed_replays_are_refused(change: dict[str, Any]) -> None:
    good = RECEIPTS["reproduced"]["after"]
    read_replay(good)
    refuses("receipt_invalid", read_replay, resealed(good, **change))


def test_a_repair_must_be_about_the_test_that_failed() -> None:
    made = RECEIPTS["reproduced"]
    refuses("receipt_invalid", read_repair, resealed(made, target={**TARGET, "symbol": "other"}))
    passing = resealed(made["after"], revision="f" * 40)
    refuses("receipt_invalid", read_repair, resealed(made, before=passing))


def test_our_review_must_approve_this_run_and_name_these_people() -> None:
    made = receipts()
    refuses("receipt_purpose_wrong", from_model_receipts, **{**made, "execution": made["replay"]})
    refused = review(
        made["execution"], proposer={"kind": "agent", "id": "writer-1"}, reviewer={"kind": "service", "id": "replayer"},
        verdict="rejected", reasons=({"code": "wrong", "message": "Wrong."},),
    )  # fmt: skip
    refuses("review_not_approved", from_model_receipts, **{**made, "review": refused})
    other = rebuild(made["review"], reviewer={"kind": "service", "id": "someone-else"})
    refuses("receipt_actor_mismatch", from_model_receipts, **{**made, "review": other})
