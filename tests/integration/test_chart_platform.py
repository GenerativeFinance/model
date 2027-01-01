"""Conformance across chart ownership boundaries using only invented data and grants."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from integration.chart_platform_fixtures import RECORDINGS, Recording, alter_chart, make_repo
from integration.chart_platform_replay import ACTOR, NOW, Commands, OfflinePorts, ensure_answer
from isolation.research_support import COMPANY, ResearchDesk
from pydantic import ValidationError

from gefi_model.contracts.chart import ChartOrigin, ChartQuestion, PinnedRecord
from gefi_model.controller.chart_rehearsal import SAVED, FixturePorts
from gefi_model.controller.chart_workflow import ChartReply, ChartWorkflow, PlatformChartReply
from gefi_model.errors import GefiModelError
from gefi_model.ports import ChartInput, ChartPlan, ChartProof


@pytest.fixture
def catalogue(tmp_path: Path) -> tuple[Commands, Path, str]:
    repo = tmp_path / "catalogue"
    return Commands(tmp_path / "commands"), repo, make_repo(repo)


def assert_private(reply: ChartReply, reason: str) -> None:
    assert reply.reason == reason
    assert (reply.source, reply.view, reply.claims, reply.evidence, reply.missing) == (None, None, (), (), ())


def test_installed_reply_keeps_legacy_output_and_binds_platform_locations(
    catalogue: tuple[Commands, Path, str],
) -> None:
    commands, _, _ = catalogue
    requested = commands.call(("explain-chart", "--example", "GF-M04"))
    (path,) = commands.files(requested)
    legacy = commands.call(("explain-chart", "--mock", "--request", path))
    platform = commands.call(("explain-chart", "--mock", "--platform", "--request", path))
    assert platform["reply"] == legacy
    assert platform["locations"]
    assert "locator" not in legacy["evidence"][0]
    with pytest.raises(ValidationError, match="authorized citation"):
        PlatformChartReply.model_validate({**platform, "locations": ()}, strict=False)
    denied = commands.call(("explain-chart", "--platform", "--request", path), (2,))
    assert (denied["reply"]["status"], denied["locations"]) == ("refused", [])


@pytest.mark.parametrize("case", RECORDINGS, ids=[case.model for case in RECORDINGS])
def test_exact_index_router_scorer_and_platform_envelope(
    catalogue: tuple[Commands, Path, str], case: Recording
) -> None:
    ports = OfflinePorts(*catalogue, case)
    workflow = ChartWorkflow(ports, now=lambda: NOW)
    envelope = workflow.run_platform(ACTOR, ports.request)
    ensure_answer(envelope, ports)
    assert envelope == PlatformChartReply.model_validate_json(envelope.canonical())
    reply = envelope.reply
    assert reply == ChartReply.model_validate_json(reply.canonical())
    assert reply.claims[0].kind in {"observed", "calculated"}
    assert getattr(reply.claims[0], "quantity").value == case.answer  # noqa: B009
    assert len(reply.missing) == (1 if case.model == "GF-M38" else 0)
    assert workflow.run(ACTOR, ports.request).canonical() == reply.canonical()
    assert ports.calls == {"authorize": 4, "read": 1, "route": 1, "verify": 1}


def test_mixed_identities_and_changed_chart_definition(catalogue: tuple[Commands, Path, str]) -> None:
    ports = OfflinePorts(*catalogue, RECORDINGS[0])
    workflow = ChartWorkflow(ports, now=lambda: NOW)
    assert_private(workflow.run(replace(ACTOR, tenant="other"), ports.request), "scope_denied")
    assert_private(workflow.run(ACTOR, ports.request.model_copy(update={"model_id": "GF-M38"})), "scope_denied")
    assert_private(
        workflow.run(ACTOR, ports.request.model_copy(update={"model_version": "synthetic-2"})), "scope_denied"
    )
    assert ports.calls["read"] == 0
    ports.read_revision = alter_chart(ports.repo)
    assert ports.read_revision != ports.rev
    assert_private(workflow.run(ACTOR, ports.request), "unverified_data")
    assert (ports.calls["read"], ports.calls["route"], ports.calls["verify"]) == (1, 0, 0)


def test_stale_saved_run_proof_cannot_authorize_indexed_rows(
    catalogue: tuple[Commands, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = OfflinePorts(*catalogue, RECORDINGS[1])
    saved = FixturePorts(SAVED).source
    assert saved is not None
    assert saved.saved_run is not None
    task, run = saved.saved_run
    chart_scope = ports.source.view.scope
    run_scope = task.scope.model_copy(update={
        "tenant": chart_scope.tenant, "principal": chart_scope.principal, "purpose": chart_scope.purpose,
        "as_of": chart_scope.as_of, "model_id": chart_scope.model.id, "model_version": chart_scope.model.version,
    })  # fmt: skip
    task = task.model_copy(update={"scope": run_scope, "product_sha": chart_scope.product_sha})
    run = run.model_copy(
        update={"scope": run_scope, "product_sha": chart_scope.product_sha, "task_digest": task.digest()}
    )
    origin = ChartOrigin(kind="specialist_run", id=run.run_key, digest=run.digest())
    view = ports.source.view.model_copy(update={"origin": origin})
    evidence = ports.source.evidence.model_copy(update={"view_digest": view.digest()})
    pin = PinnedRecord(id=view.view_id, digest=view.digest())
    ports.request = ports.request.model_copy(update={"origin": origin, "view": pin})
    ports.grant = replace(ports.grant, origin=origin, view=pin, evidence_digest=evidence.digest())
    # The run names this old task digest, while the platform presents a later task revision.
    stale = task.model_copy(update={"question": "Updated saved-run question"})
    original = ports.read

    def read(*args: object, **kwargs: float) -> ChartInput:
        accepted = original(ports.grant, deadline=kwargs["deadline"])
        bound = accepted.view.model_copy(update={"origin": origin})
        return ChartInput(bound, evidence, (task, run))

    monkeypatch.setattr(ports, "read", read)
    ensure_answer(ChartWorkflow(ports, now=lambda: NOW).run_platform(ACTOR, ports.request), ports)

    def stale_read(*args: object, **kwargs: float) -> ChartInput:
        accepted = read(*args, **kwargs)
        return replace(accepted, saved_run=(stale, run))

    monkeypatch.setattr(ports, "read", stale_read)
    assert_private(ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.request), "unverified_data")
    assert (ports.calls["read"], ports.calls["route"], ports.calls["verify"]) == (2, 1, 1)


def test_wrong_cent_is_scored_and_interrupted_publication_can_retry(
    catalogue: tuple[Commands, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports = OfflinePorts(*catalogue, RECORDINGS[1])
    ports.candidate_quantity = "-120001"
    bad = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.request)
    assert_private(bad, "unverified_data")
    assert ports.verdict is not None
    assert ports.verdict["false_claims"] == 1
    assert ports.verdict["scores"][0]["numeric"] == "failed"
    ports.candidate_quantity = ports.case.answer
    original = ports.verify

    def interrupted(question: ChartQuestion, source: ChartInput, plan: ChartPlan, *, deadline: float) -> ChartProof:
        original(question, source, plan, deadline=deadline)
        raise TimeoutError

    workflow = ChartWorkflow(ports, now=lambda: NOW)
    with monkeypatch.context() as patch:
        patch.setattr(ports, "verify", interrupted)
        assert_private(workflow.run(ACTOR, ports.request), "deadline_exceeded")
    ensure_answer(workflow.run_platform(ACTOR, ports.request), ports)
    assert ports.calls["verify"] == 3


@pytest.mark.parametrize(("index", "question", "reason"), [
    (2, "Did the breakout hold?", "ambiguous_question"),
    (4, "Will volatility rise next month?", "unreviewed_forecast"),
])  # fmt: skip
def test_pattern_and_prediction_do_not_become_numeric_claims(
    catalogue: tuple[Commands, Path, str],
    index: int,
    question: str,
    reason: str,
) -> None:
    ports = OfflinePorts(*catalogue, RECORDINGS[index])
    response = ChartWorkflow(ports, now=lambda: NOW).run(ACTOR, ports.request.model_copy(update={"question": question}))
    assert_private(response, reason)
    assert (ports.calls["route"], ports.calls["verify"]) == (1, 0)


@pytest.mark.parametrize("withdraw_on_replay", [False, True])
def test_actual_study_authority_blocks_publication_and_replay(
    catalogue: tuple[Commands, Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    withdraw_on_replay: bool,
) -> None:
    ports = OfflinePorts(*catalogue, RECORDINGS[0])
    desk = ResearchDesk(tmp_path / "desk")
    plan = desk.plan(action="inspect", permissions=("inspect", "retain"), retain=True)
    (member,) = plan.parents
    selected = ports.source.view.scope.dataset
    # The study fixture signs the exact index source generation; no private data is loaded by the fixture gate.
    parent = member.scope.parent.model_copy(update={"dataset": selected.id, "generation": selected.digest,
        "content_sha256": selected.digest, "rows": len(ports.source.view.rows)})  # fmt: skip
    scope = member.scope.model_copy(update={"parent": parent})
    desk.rights[scope.identity()] = frozenset(scope.permissions)
    body = desk.world.grant_body()
    body.update(grant_id="chart-study", task_id=plan.task, task_digest=scope.identity(),
                principal=COMPANY.principal.to_wire(), session=COMPANY.session, capabilities=["repo_read"],
                read_paths=["policy/.financial-research-authority"], write_paths=[], commands=[])  # fmt: skip
    grant = desk.world.register(body)
    plan = plan.model_copy(update={"parents": (member.model_copy(update={"grant": grant, "scope": scope}),)})
    authority = desk.authority()

    def allowed() -> bool:
        try:
            with authority.permit(COMPANY, plan, "reuse" if withdraw_on_replay else "publish"):
                pass
        except GefiModelError as error:
            if error.code != "grant_revoked":
                raise
            return False
        return True

    ports = OfflinePorts(*catalogue, RECORDINGS[0], authority_revision=plan.identity())
    ports.permitted = allowed
    workflow = ChartWorkflow(ports, now=lambda: NOW)
    original = ports.verify

    def withdraw(question: ChartQuestion, source: ChartInput, route: ChartPlan, *, deadline: float) -> ChartProof:
        proof = original(question, source, route, deadline=deadline)
        desk.world.revoke(grant)
        return proof

    if withdraw_on_replay:
        ensure_answer(workflow.run_platform(ACTOR, ports.request), ports)
        desk.world.revoke(grant)
    else:
        monkeypatch.setattr(ports, "verify", withdraw)
    denied = workflow.run_platform(ACTOR, ports.request)
    assert_private(denied.reply, "scope_denied")
    assert denied.locations == ()
    assert (ports.calls["read"], ports.calls["route"], ports.calls["verify"]) == (1, 1, 1)
