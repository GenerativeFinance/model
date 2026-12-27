"""Prints how long decisions take: `PYTHONPATH=tests python -m isolation.timing`. It asserts nothing about time."""

from __future__ import annotations

import json
import statistics
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from isolation.test_study import NOW, control
from isolation.world import KEYS, World

from gefi_model.policy.common import Denied
from gefi_model.policy.signing import OpenSsl, sign
from gefi_model.profiles.protocols.assess import assess
from gefi_model.profiles.protocols.eligibility import evaluate, institution_view
from gefi_model.profiles.protocols.history import ROUND, History, groups
from gefi_model.profiles.protocols.overlap import exposes_few
from gefi_model.profiles.protocols.study import ConsentWithdrawal

SIZES = (10, 100, 1000, 10_000)


def measure(call: Callable[[], object], rounds: int) -> dict[str, float]:
    taken = []
    for _ in range(rounds):
        began = time.perf_counter()
        call()
        taken.append((time.perf_counter() - began) * 1000)
    taken.sort()
    return {
        "calls": rounds,
        "median_ms": round(statistics.median(taken), 3),
        "slowest_ms": round(taken[-1], 3),
    }


def broker(folder: Path) -> dict[str, Any]:
    world = World(folder)
    world.start()
    body = world.grant_body()
    body["budget"]["tool_calls"] = 256
    grant = world.register(body)
    stranger = "0" * 64

    def refused() -> None:
        try:
            world.invoke(stranger, "repo_read", path="docs/readme.md")
        except Denied:
            return
        raise RuntimeError("an unknown grant was allowed")

    found: dict[str, Any] = {
        "read_allowed": measure(lambda: world.invoke(grant, "repo_read", path="docs/readme.md"), 150),
        "unknown_grant_refused": measure(refused, 150),
        "poll_of_a_running_guest": measure(lambda: world.ledger.still_authorized(grant), 150),
        "whole_audit_chain": measure(world.ledger.verify_audit, 20) | {"rows": len(world.ledger.audit_records())},
        "hmac_signature": measure(lambda: sign("k-issuer", KEYS["k-issuer"], body), 200),
    }
    tool = OpenSsl()
    public = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
    found["ed25519_check_by_openssl"] = measure(lambda: tool.verify(public, b"x", bytes(64)), 50)
    return found


def study() -> dict[str, Any]:
    found = {}
    for size in SIZES:
        authority, evidence = control.documents(size=size, institutions=5)
        gone = authority.model_copy(
            update={"withdrawals": (ConsentWithdrawal(consent_id="consent-0", at="2026-12-26T09:00:00Z"),)}
        )
        own = authority.participants.members[0].institution
        rounds = max(3, 200 // size)
        found[str(size)] = {
            "decision": measure(lambda a=authority, e=evidence: evaluate(a, e, key=control.KEY, now=NOW), rounds),  # type: ignore[misc]
            "decision_after_a_withdrawal": measure(
                lambda a=gone, e=evidence: evaluate(a, e, key=control.KEY, now=NOW),  # type: ignore[misc]
                rounds,
            ),
            "view_of_one_institution": measure(
                lambda a=authority, e=evidence, o=own: institution_view(a, e, o, key=control.KEY, now=NOW),  # type: ignore[misc]
                rounds,
            ),
        }
    return found


def assurance() -> dict[str, Any]:
    """The decision with terms, and what a withdrawal costs: a new decision and the list of affected rounds."""
    found: dict[str, Any] = {}
    for size in SIZES:
        authority, evidence = control.documents(size=size, institutions=5)
        terms, record, _ = control.companions(authority, evidence, cohort=5)
        # The public simulation takes at most 64 clients, so no exchange fits a larger cohort. It is left out.
        documents = (authority, evidence, terms, record, None)
        gone = authority.model_copy(
            update={"withdrawals": (ConsentWithdrawal(consent_id="consent-0", at="2026-12-26T09:00:00Z"),)}
        )
        pairs = [(row.participant, row.institution) for row in evidence.contributions]
        entry = {
            "contract": ROUND, "study_id": "study-1", "evidence": "", "accounted": False, "scope": None,
            "contributors": groups(control.KEY, "study-1", pairs),
        }  # fmt: skip
        history = History(tuple(entry | {"round_id": f"round-{n}", "number": n} for n in range(1, 11)))
        rounds = max(3, 200 // size)
        found[str(size)] = {
            "decision": measure(lambda d=documents: assess(*d, key=control.KEY, now=NOW), rounds),  # type: ignore[misc]
            "decision_after_ten_rounds": measure(
                lambda d=documents, h=history: assess(*d, key=control.KEY, now=NOW, history=h),  # type: ignore[misc]
                rounds,
            ),
            "decision_after_a_withdrawal": measure(
                lambda d=(gone, *documents[1:]): assess(*d, key=control.KEY, now=NOW),  # type: ignore[misc]
                rounds,
            ),
            "affected_rounds_of_ten": measure(
                lambda a=gone, h=history: h.affected(a, control.KEY),  # type: ignore[misc]
                rounds,
            ),
        }
    return found


def overlaps() -> dict[str, Any]:
    """A thousand participants, of whom others are missing in each round."""
    found = {}
    for count in (2, 10, 30, 60):
        sets = [{f"p{n}": f"i{n % 5}" for n in range(1000) if n % (count + 7) != skip} for skip in range(count)]
        found[str(count)] = measure(lambda s=sets: exposes_few(s, 3, 3), 3)  # type: ignore[misc]
    return found


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        report = {
            "broker": broker(Path(temporary)),
            "study_by_participants": study(),
            "assurance_by_participants": assurance(),
            "overlap_by_rounds": overlaps(),
        }
        print(json.dumps(report, indent=2))
