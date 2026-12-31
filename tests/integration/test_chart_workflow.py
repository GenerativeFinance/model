from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from gefi_model.contracts import ContractRegistry
from gefi_model.contracts.chart import ChartQuestion, ChartRow, RowRange
from gefi_model.contracts.chart_explanation import Answered
from gefi_model.contracts.common import Integration
from gefi_model.controller.chart_rehearsal import ACTOR, NOW, SAVED, FixturePorts
from gefi_model.controller.chart_workflow import ChartReply, ChartRequest, ChartWorkflow
from gefi_model.errors import ContractError
from gefi_model.ports import ChartActor, ChartGrant, ChartInput, ChartPlan, ChartProof


@pytest.mark.parametrize(
    ("model", "axis", "claim", "exact", "missing"),
    [
        ("GF-M04", "maturity", "calculated", "43/4", 0),
        ("GF-M38", "date", "hypothetical", "42500", 1),
        ("GF-M01", "date", "calculated", "250", 1),
        ("GF-M55", "category", "calculated", "75", 0),
    ],
)
def test_chart_evidence_and_scoped_replay(model: str, axis: str, claim: str, exact: str, missing: int) -> None:
    ports = FixturePorts(model)
    controller = ChartWorkflow(ports, now=lambda: NOW)
    reply = controller.run(ACTOR, ports.example)
    assert reply.axis is not None
    assert (reply.status, reply.axis.kind, reply.integration, reply.qualifies) == ("answered", axis, "mock", "nothing")
    assert exact in reply.summary
    assert any(item.kind == claim for item in reply.claims)
    assert reply.model_id == model
    assert len(reply.missing) == missing
    assert {item.cell.series for item in reply.evidence} <= set(ports.example.series)
    assert all(ports.example.rows.start <= item.cell.row < ports.example.rows.stop for item in reply.evidence)
    assert len({item.ref for item in reply.evidence}) == len(reply.evidence)
    assert reply.view == ports.example.view
    assert ports.question is not None
    assert reply.question_digest == ports.question.digest()
    if model == "GF-M04":
        assert "18 months" in reply.summary
        assert reply.alternatives[0].alternative_to == "shape"
    if model == "GF-M38":
        assert reply.missing[0].axis_label == "2026-03-01"
        assert "42500 USD minor units" in reply.summary
    assert controller.run(ACTOR, ports.example).canonical() == reply.canonical()
    assert (ports.authorizations, ports.reads, ports.routes, ports.verifications) == (4, 1, 1, 1)

    changed = ports.example.model_copy(update={"question": "A different question"})
    assert controller.run(ACTOR, changed).reason == "request_conflict"
    foreign = replace(ACTOR, tenant="other-tenant")
    denied = controller.run(foreign, ports.example)
    assert (denied.reason, denied.source, denied.evidence) == ("scope_denied", None, ())
    assert (ports.reads, ports.routes, ports.verifications) == (1, 1, 1)


def test_documented_no_chart_is_distinct_from_an_unauthorized_reference() -> None:
    ports = FixturePorts("GF-M76")
    controller = ChartWorkflow(ports, now=lambda: NOW)
    empty = controller.run(ACTOR, ports.example)
    denied = controller.run(replace(ACTOR, tenant="foreign-tenant"), ports.example)
    assert empty.integration is Integration.MOCK
    assert (empty.reason, denied.reason) == ("no_chart", "scope_denied")
    assert (ports.reads, ports.routes, ports.verifications) == (0, 0, 0)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"series": ("reference",)}, "ambiguous_series"),
        ({"rows": RowRange(start=6, stop=10)}, "ambiguous_range"),
        ({"series": ()}, "ambiguous_series"),
    ],
)
def test_invalid_selections_do_not_reach_routing_or_verification(changes: dict[str, object], reason: str) -> None:
    ports = FixturePorts("GF-M04")
    answer = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.example.model_copy(update=changes))
    assert (answer.status, answer.reason, answer.evidence) == ("clarify", reason, ())
    assert (ports.routes, ports.verifications) == (0, 0)


def test_deadline_and_forecast_do_not_invoke_the_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = FixturePorts("GF-M38")
    monkeypatch.setattr(
        ports, "route", lambda question, *args, **kwargs: ChartPlan(question.digest(), "forecast", b"fixture")
    )
    result = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.example)
    assert result.reason == "unreviewed_forecast"
    assert ports.verifications == 0

    ticks = iter([0.0, 0.1, 0.2, 2.0])
    result = ChartWorkflow(ports, now=lambda: NOW, timer=lambda: next(ticks)).run(ACTOR, ports.example)
    assert (result.reason, ports.reads, ports.verifications) == ("deadline_exceeded", 1, 0)


def test_mismatched_router_proposal_never_reaches_deterministic_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = FixturePorts("GF-M38")
    monkeypatch.setattr(ports, "route", lambda *args, **kwargs: ChartPlan("0" * 64, "compare", b"fixture"))
    reply = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.example)
    assert (reply.reason, reply.evidence, ports.verifications) == ("unverified_data", (), 0)


def test_forged_number_or_view_cannot_leave_the_controller(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = FixturePorts("GF-M04")
    assert ports.proof is not None
    assert ports.source is not None
    proof, source = ports.proof, ports.source
    outcome = proof.explanation.outcome
    assert isinstance(outcome, Answered)
    observed = outcome.claims[0]
    assert observed.kind == "observed"
    changed = observed.model_copy(update={"quantity": observed.quantity.model_copy(update={"value": "3"})})
    corrupt = outcome.model_copy(update={"claims": (changed, *outcome.claims[1:])})
    monkeypatch.setattr(
        ports, "proof", replace(proof, explanation=proof.explanation.model_copy(update={"outcome": corrupt}))
    )
    reply = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.example)
    assert (reply.reason, reply.evidence, reply.claims) == ("unverified_data", (), ())

    rows = (ChartRow(axis="6", values=("0", "400")), *source.view.rows[1:])
    view = source.view.model_copy(update={"rows": rows})
    monkeypatch.setattr(ports, "read", lambda *args, **kwargs: replace(source, view=view))
    ports.routes = 0
    reply = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.example)
    assert (reply.reason, reply.evidence, ports.routes) == ("unverified_data", (), 0)


def test_withdrawal_during_proof_and_replay_rechecks_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = FixturePorts("GF-M38")
    verify, authorize = ports.verify, ports.authorize
    withdrawn = False

    def verify_then_withdraw(
        question: ChartQuestion, source: ChartInput, plan: ChartPlan, *, deadline: float
    ) -> ChartProof:
        nonlocal withdrawn
        result = verify(question, source, plan, deadline=deadline)
        withdrawn = True
        return result

    monkeypatch.setattr(ports, "authorize", lambda *args, **kw: None if withdrawn else authorize(*args, **kw))
    monkeypatch.setattr(ports, "verify", verify_then_withdraw)
    controller = ChartWorkflow(ports, now=lambda: NOW)
    denied = controller.run(ACTOR, ports.example)
    assert (denied.reason, denied.evidence) == ("scope_denied", ())
    assert ports.verifications == 1

    monkeypatch.setattr(ports, "verify", verify)
    withdrawn = False
    assert controller.run(ACTOR, ports.example).status == "answered"
    withdrawn = True
    assert controller.run(ACTOR, ports.example).reason == "scope_denied"
    assert ports.verifications == 2


def test_competing_duplicate_and_interrupted_request_do_not_publish_partial_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports = FixturePorts("GF-M38")
    entered, leave = Event(), Event()

    def interrupt(question: ChartQuestion, source: ChartInput, plan: ChartPlan, *, deadline: float) -> ChartProof:
        entered.set()
        assert leave.wait(timeout=3)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(ports, "verify", interrupt)
        controller = ChartWorkflow(ports, now=lambda: NOW)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(controller.run, ACTOR, ports.example)
            assert entered.wait(timeout=3)
            try:
                assert controller.run(ACTOR, ports.example).reason == "in_progress"
                altered = ports.example.model_copy(update={"question": "Other question"})
                assert controller.run(ACTOR, altered).reason == "request_conflict"
            finally:
                leave.set()
            with pytest.raises(InterruptedError):
                future.result(timeout=3)
    assert controller.run(ACTOR, ports.example).status == "answered"
    assert controller.run(ACTOR, ports.example).status == "answered"
    assert (ports.reads, ports.verifications) == (2, 1)


def test_saved_run_requires_the_exact_task_and_current_run_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = FixturePorts(SAVED)
    source = ports.source
    assert source is not None
    assert source.saved_run is not None
    task, run = source.saved_run
    request = ports.example
    assert request.origin.kind == "specialist_run"
    assert ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, request).source == request.origin

    for saved in (None, (task, run.model_copy(update={"delivered": "e" * 64}))):
        broken = replace(source, saved_run=saved)
        monkeypatch.setattr(ports, "read", lambda *args, broken=broken, **kwargs: broken)
        answer = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, request)
        assert (answer.status, answer.reason, answer.evidence) == ("refused", "unverified_data", ())
    assert ports.verifications == 1


def test_trusted_but_cross_tenant_or_expired_grant_never_opens_data(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = FixturePorts("GF-M38")
    grant = ports.authorize(ACTOR, ports.example, deadline=10.0)
    assert isinstance(grant, ChartGrant)
    monkeypatch.setattr(ports, "authorize", lambda *args, **kwargs: grant)
    expired = ChartWorkflow(ports, now=lambda: grant.expires_at).run(ACTOR, ports.example)
    foreign = ChartWorkflow(ports, now=lambda: NOW).run(
        ChartActor("foreign", ACTOR.principal, ACTOR.purpose), ports.example
    )
    assert expired.reason == foreign.reason == "scope_denied"
    assert ports.reads == ports.routes == 0


def test_wire_cannot_supply_authority_or_mix_refusal_with_chart_data() -> None:
    ports = FixturePorts("GF-M04")
    registry = ContractRegistry((ChartRequest, ChartReply))
    request = ports.example.to_wire()
    assert registry.parse_value(request) == ports.example
    with pytest.raises(ContractError, match="tenant"):
        registry.parse_value(request | {"tenant": "fixture-tenant"})

    reply = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.example)
    assert registry.parse(reply.canonical()) == reply
    with pytest.raises(ContractError, match="may not disclose"):
        registry.parse_value(reply.to_wire() | {"status": "refused", "reason": "scope_denied"})
