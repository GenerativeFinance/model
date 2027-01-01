"""Cross-control regressions with invented authority and no live execution."""

from __future__ import annotations

from pathlib import Path

import pytest
from integration.test_capability_qualification import NOW, Registry, assessment, request, scope
from isolation.research_support import COMPANY, ResearchDesk
from isolation.test_ops import refused, start

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.ops.drill import Site
from gefi_model.ops.incident import triage
from gefi_model.policy.broker import REQUEST
from gefi_model.policy.common import Denied
from gefi_model.science.capabilities import DataBinding, capability_matrix


@pytest.mark.parametrize("release", [False, True])
def test_admission_does_not_cross_a_halt_or_epoch_change(tmp_path: Path, release: bool) -> None:
    site = Site(tmp_path)
    ops = site.operations(None)
    site.release(ops)
    operator = site.operations(ops.noted_trust_head)

    def last_probe() -> bool:
        operator.emergency_halt()
        if release:
            site.release(operator)
        return True

    ops._runtime = last_probe
    reason = "grant_stale_epoch" if release else "emergency_halt"
    assert refused("not_ready", lambda: start(ops, "stale")).detail == {"checks": [f"authority_audit:{reason}"]}
    assert ops.events.open_runs() == []
    assert all(event.body.kind != "attempt_started" for event in ops.events.events())
    fresh = site.operations(operator.noted_trust_head)
    if not release:
        site.release(fresh)
    assert start(fresh, "fresh") == 1


def test_event_store_contention_does_not_hold_authority_open(tmp_path: Path) -> None:
    site = Site(tmp_path)
    ops = site.operations(None)
    site.release(ops)
    with ops.events.write():
        refused("state_locked", lambda: start(ops, "busy"))
        ops.ledger.engage_halt()
        assert ops.ledger.status()["halted"]
    assert ops.emergency_halt() == []
    assert ops.events.open_runs() == []


def test_a_partial_halt_must_reconcile_before_a_fresh_operator_releases(tmp_path: Path) -> None:
    site = Site(tmp_path)
    ops = site.operations(None)
    site.release(ops)
    healthy = ops.health()
    assert triage(healthy).level == "normal"
    incomplete = healthy.model_copy(update={"checks": tuple(c for c in healthy.checks if c.name != "runtime")})
    assert triage(incomplete).failed_checks == ("runtime",)
    start(ops, "in-flight")
    ops.ledger.engage_halt()  # The authority halt committed before the event ledger was reconciled.
    fresh = site.operations(ops.noted_trust_head)
    assert triage(fresh.health()).actions == (
        "keep_work_blocked",
        "reconcile_workers_and_authority",
        "notify_duty_operator",
    )
    failure = refused("resume_blocked", lambda: site.release(fresh))
    assert failure.detail == {"checks": ["halt_cleanup:halt_cleanup_pending"]}
    assert fresh.emergency_halt() == ["in-flight"]
    site.release(fresh)
    assert start(fresh, "new-epoch") == 2
    stale = site.operations(fresh.noted_trust_head, noted_audit_head=digest("unavailable checkpoint"))
    incident = triage(stale.health())
    assert incident.level == "security"
    assert incident.failed_checks == ("authority_audit",)
    assert "escalate_to_security" in incident.actions


def test_research_access_does_not_open_execution_capabilities(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    inspection = desk.plan(action="inspect", permissions=("inspect",))
    for action in (
        {"capability": "test_execute", "command": "unit-tests", "candidate_digest": digest("candidate"),
         "test_manifest_digest": digest("tests")},
        {"capability": "financial_execute"},
    ):  # fmt: skip
        with pytest.raises(Denied) as denied:
            desk.world.broker.invoke(
                COMPANY, inspection.parents[0].grant,
                canonical_bytes({"contract": REQUEST, **action}),
            )  # fmt: skip
        assert denied.value.code == "operation_denied"
    assert desk.reads == []


def test_expired_and_withdrawn_capability_records_need_a_verified_replacement() -> None:
    original = scope()
    original_evidence = assessment(original)
    assert original_evidence.review is not None
    expired = original_evidence.model_copy(update={
        "review": original_evidence.review.model_copy(update={"expires_at": NOW}),
    })  # fmt: skip
    authority = Registry(original_evidence, expired)
    new_data = DataBinding(snapshot=digest("new data"), rights=digest("new rights"))
    target = original.model_copy(update={"data": (new_data,)})
    replacement = assessment(target)
    result = capability_matrix(request(original, evidence=(expired,)), NOW, authority=authority)
    assert all(row.status == "disabled" for row in result.rows)
    authority.withdrawn.add(original.data[0].snapshot)
    result = capability_matrix(request(original, evidence=(original_evidence,)), NOW, authority=authority)
    assert all(row.status == "disabled" for row in result.rows)
    assert result.authorizes is False
    wanted = request(target, evidence=(replacement,))
    before = capability_matrix(wanted, NOW, authority=authority)
    assert all(row.status == "disabled" for row in before.rows)
    authority.verified.add(replacement.identity)
    after = capability_matrix(wanted, NOW, authority=authority)
    assert [row.capability for row in after.rows if row.status == "ready_for_owner"] == [target.capability]
    assert after.authorizes is False
