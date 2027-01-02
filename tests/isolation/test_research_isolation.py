"""Financial study boundaries with synthetic rights, jobs, data and recovery."""

from __future__ import annotations

import multiprocessing
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from isolation.research_support import COMPANY, FUND, OUTPUT, ResearchDesk, answer
from isolation.world import NOW

from gefi_model.canonical import canonical_bytes
from gefi_model.policy.common import Denied
from gefi_model.policy.grants import RESEARCH_SCOPE_PATH
from gefi_model.policy.research import DatasetGeneration, StudyPlan
from gefi_model.runner.boundary import GuestResult, GuestSpec, StopReason


def denied(code: str, action: Callable[[], object]) -> None:
    with pytest.raises(Denied) as error:
        action()
    assert error.value.code == code


def test_inspection_is_possible_without_granting_training_or_repo_access(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    allowed = desk.plan(action="inspect", permissions=("inspect",))
    only_inspect = desk.plan(action="fit", permissions=("inspect",))
    with closing(desk.runner(allowed)) as runner:
        outcome = runner.run(COMPANY, allowed, "view")
        assert outcome.payload == OUTPUT
        assert outcome.receipt["integration"] == "mock"
        denied("research_use_denied", lambda: runner.export(COMPANY, allowed, "view"))
    with closing(desk.runner(only_inspect, state="training")) as runner:
        denied("research_use_denied", lambda: runner.run(COMPANY, only_inspect, "train"))
    assert len(desk.reads) == 1
    denied(
        "operation_denied",
        lambda: desk.world.broker.invoke(
            COMPANY,
            allowed.parents[0].grant,
            canonical_bytes(
                {
                    "contract": "gefi.model.broker-request.v1",
                    "capability": "repo_read",
                    "path": RESEARCH_SCOPE_PATH,
                }
            ),
        ),
    )


def test_every_parent_must_allow_derivation_retention_and_export(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    no_derivation = desk.plan(count=10, final_permissions=("inspect",))
    no_retain = desk.plan(count=10, retain=True, final_permissions=("inspect", "derive"))
    no_export = desk.plan(count=10, retain=True, final_permissions=("inspect", "derive", "retain"))
    with closing(desk.runner(no_derivation)) as runner:
        denied("research_use_denied", lambda: runner.run(COMPANY, no_derivation, "derive"))
        denied("research_use_denied", lambda: runner.run(COMPANY, no_retain, "retain"))
        assert desk.reads == []
        assert runner.run(COMPANY, no_export, "research").payload == OUTPUT
        assert runner.reuse(COMPANY, no_export, "research") == OUTPUT
        denied("research_use_denied", lambda: runner.export(COMPANY, no_export, "research"))
        assert len(desk.reads) == 10


def test_target_and_purpose_cannot_be_relabelled(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    target = desk.plan(count=2, action="fit", final_role="target")
    with closing(desk.runner(target)) as runner:
        denied("research_target_use_denied", lambda: runner.run(COMPANY, target, "fit"))
    evaluated = desk.plan(action="evaluate", final_role="target")
    with closing(desk.runner(evaluated, state="eval")) as runner:
        assert runner.run(COMPANY, evaluated, "evaluate").payload == OUTPUT
        other = evaluated.model_copy(update={"purpose": "unrelated-task"})
        denied("research_scope_mismatch", lambda: runner.run(COMPANY, other, "evaluate"))
        parent = evaluated.parents[0]
        changed = parent.model_copy(
            update={
                "scope": parent.scope.model_copy(
                    update={
                        "parent": parent.scope.parent.model_copy(update={"role": "input"}),
                    }
                )
            }
        )
        denied(
            "research_scope_mismatch",
            lambda: runner.run(
                COMPANY,
                evaluated.model_copy(update={"parents": (changed,)}),
                "evaluate",
            ),
        )


def test_unrelated_tenant_cannot_use_another_tenants_result_or_cancellation(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    company = desk.plan(retain=True)
    fund = desk.plan(retain=True, tenant="fund", caller=FUND)
    assert company.parents[0].scope.parent.dataset == fund.parents[0].scope.parent.dataset
    with closing(desk.runner(company)) as runner:
        assert runner.run(COMPANY, company, "a").payload == OUTPUT
        denied("principal_mismatch", lambda: runner.cancel(FUND, company, "a"))
        denied("principal_mismatch", lambda: runner.reuse(FUND, company, "a"))
        denied("research_cache_unavailable", lambda: runner.reuse(FUND, fund, "a"))
        assert runner.run(FUND, fund, "a").payload == OUTPUT
        assert runner.export(FUND, fund, "a") == OUTPUT
    assert b"secret" not in canonical_bytes(desk.world.ledger.audit_records())


def test_withdrawal_cancels_running_parent_but_does_not_spill_to_other_work(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    company = desk.plan(count=10, retain=True)
    fund = desk.plan(tenant="fund", caller=FUND)
    ready = threading.Event()
    revoked = threading.Event()

    def respond(spec: GuestSpec, stop: StopReason) -> GuestResult:
        if b"company-secret" in (spec.inputs / "000.json").read_bytes():
            ready.set()
            assert revoked.wait(5)
            assert stop() == "grant_revoked"
            # A backend result after revocation is withheld even if it reports an exit and a payload.
            return GuestResult("exited", 0, artifacts={"result.json": OUTPUT})
        return answer(spec, stop)

    with closing(desk.runner(company, answer_with=respond)) as runner, ThreadPoolExecutor(2) as pool:
        first = pool.submit(runner.run, COMPANY, company, "same-label")
        assert ready.wait(5)
        second = pool.submit(runner.run, FUND, fund, "same-label")
        assert second.result(timeout=5).payload == OUTPUT
        desk.world.revoke(company.parents[-1].grant)
        revoked.set()
        stopped = first.result(timeout=5)
        assert stopped.receipt["reason"] == "grant_revoked"
        assert stopped.payload is None
        assert list((tmp_path / "runner" / "artifacts").iterdir()) == []


def test_a_withdrawn_generation_blocks_a_restored_cache_and_stale_authority(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(retain=True)
    with closing(desk.runner(plan)) as runner:
        assert runner.run(COMPANY, plan, "saved").payload == OUTPUT
    shutil.copytree(tmp_path / "runner", tmp_path / "cache-copy")
    early = desk.world.path.read_bytes()
    desk.rights[plan.parents[0].scope.identity()] = frozenset()
    with closing(desk.runner(plan, state="cache-copy")) as restored:
        denied("research_use_denied", lambda: restored.reuse(COMPANY, plan, "saved"))
        denied("research_use_denied", lambda: restored.export(COMPANY, plan, "saved"))
    desk.world.revoke(plan.parents[0].grant)
    known = desk.world.ledger.audit_checkpoint()
    desk.world.path.write_bytes(early)
    desk.world.open()
    denied("ledger_integrity_failed", lambda: desk.authority(checkpoint=known))


def test_a_study_grant_expires_durably_and_clock_rollback_is_refused(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(retain=True, expires_at=NOW + 30)
    with closing(desk.runner(plan)) as runner:
        assert runner.run(COMPANY, plan, "saved").payload == OUTPUT
        desk.world.now = NOW + 30
        denied("grant_expired", lambda: runner.reuse(COMPANY, plan, "saved"))
    checkpoint = desk.world.ledger.audit_checkpoint()
    desk.world.now = NOW + 1
    desk.world.open()
    with closing(desk.runner(plan, authority=desk.authority(checkpoint=checkpoint))) as restarted:
        denied("clock_moved_backwards", lambda: restarted.export(COMPANY, plan, "saved"))
    assert desk.world.ledger.audit_checkpoint().last_time == NOW + 30


def test_authority_expires_during_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(retain=True, expires_at=NOW + 5)
    with closing(desk.runner(plan)) as runner:
        retain = runner._retain

        def late(run_id: str, raw: bytes) -> None:
            retain(run_id, raw)
            desk.world.now += 5

        monkeypatch.setattr(runner, "_retain", late)
        output = runner.run(COMPANY, plan, "late")
        assert output.receipt["reason"] == "authority_expired_during_decision"
        assert output.payload is None
        assert list((tmp_path / "runner" / "artifacts").iterdir()) == []


@pytest.mark.parametrize("reason", ["grant_revoked", "grant_expired", "research_use_denied"])
def test_authority_is_rechecked_after_private_input_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(count=2, retain=True, expires_at=NOW + 5)
    parent = plan.parents[-1]
    with closing(desk.runner(plan)) as runner:
        clean = runner._clean
        changed = False

        def finish_inputs(run_id: str, *, discard_artifact: bool) -> None:
            nonlocal changed
            clean(run_id, discard_artifact=discard_artifact)
            if not changed:
                changed = True
                if reason == "grant_revoked":
                    desk.world.revoke(parent.grant)
                elif reason == "grant_expired":
                    desk.world.now = NOW + 5
                else:
                    desk.rights[parent.scope.identity()] = frozenset()

        monkeypatch.setattr(runner, "_clean", finish_inputs)
        result = runner.run(COMPANY, plan, "late-change")
        assert changed
        assert (result.receipt["state"], result.receipt["reason"], result.payload) == ("withheld", reason, None)
        assert "artifact_sha256" not in result.receipt
        assert runner._journal.receipts() == [result.receipt]
        denied(reason, lambda: runner.reuse(COMPANY, plan, "late-change"))
    for folder in ("scratch", "artifacts"):
        assert not list((tmp_path / "runner" / folder).iterdir())


def test_cancel_before_terminal_commit_withholds_the_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(retain=True)
    other = desk.plan(retain=True, tenant="fund", caller=FUND)
    ready, release = threading.Event(), threading.Event()
    with closing(desk.runner(plan)) as runner, ThreadPoolExecutor(2) as pool:
        finish = runner._journal.finish
        plan_id = plan.identity()

        def hold_publication(run_id: str, receipt: dict[str, object], *, unless_cancelled: bool = False) -> bool:
            if receipt.get("plan") == plan_id:
                ready.set()
                assert release.wait(5)
            return finish(run_id, receipt, unless_cancelled=unless_cancelled)

        monkeypatch.setattr(runner._journal, "finish", hold_publication)
        active = pool.submit(runner.run, COMPANY, plan, "same-label")
        try:
            assert ready.wait(5)
            competing = pool.submit(runner.run, FUND, other, "same-label")
            other_result = competing.result(timeout=5)
            runner.cancel(COMPANY, plan, "same-label")
        finally:
            release.set()
        stopped = active.result(timeout=5)
        assert (stopped.receipt["reason"], stopped.payload) == ("run_cancelled", None)
        assert runner.run(COMPANY, plan, "same-label") == stopped
        assert runner.export(FUND, other, "same-label") == other_result.payload == OUTPUT
        assert [path.name for path in (tmp_path / "runner" / "artifacts").iterdir()] == [other_result.receipt["run_id"]]


def test_tightest_row_and_compute_limits_are_selected(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    too_many = desk.plan(count=3, max_rows=2)
    limited = desk.plan(count=3, budget={"wall_seconds": 3, "cpu_seconds": 1, "output_bytes": 64, "disk_mb": 1})

    def sized(spec: GuestSpec, stop: StopReason) -> GuestResult:
        assert 0 < spec.limits.wall_seconds <= 3
        assert spec.limits.cpu_seconds == 1
        assert spec.limits.output_bytes == 64
        assert spec.limits.storage_bytes == 1024 * 1024
        return answer(spec, stop)

    with closing(desk.runner(limited, answer_with=sized)) as runner:
        denied("research_input_limit", lambda: runner.run(COMPANY, too_many, "rows"))
        assert runner.run(COMPANY, limited, "bounded").payload == OUTPUT
        corrupt = limited.parents[0].scope.parent.generation
        desk.data[corrupt] = b'[{"forged":1}]'
        assert runner.run(COMPANY, limited, "wrong").receipt["reason"] == "blob_mismatch"


def _interrupt(desk: ResearchDesk, plan: StudyPlan, predecessor: str) -> None:
    def interrupted(spec: GuestSpec, stop: StopReason) -> GuestResult:
        if (spec.inputs / "checkpoint.json").read_bytes() != OUTPUT:
            os._exit(99)
        os._exit(73)

    with closing(desk.runner(plan, answer_with=interrupted)) as runner:
        runner.run(COMPANY, plan, "interrupted", checkpoint=predecessor)


def test_interrupted_work_recovers_and_resumes_a_retained_checkpoint(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(retain=True)
    with closing(desk.runner(plan)) as runner:
        checkpoint = runner.run(COMPANY, plan, "checkpoint").receipt["request_sha256"]
    process = multiprocessing.get_context("fork").Process(target=_interrupt, args=(desk, plan, checkpoint))
    process.start()
    process.join(10)
    if process.is_alive():
        process.kill()
        process.join()
        pytest.fail("the synthetic interruption did not reach the guest")
    assert process.exitcode == 73
    assert list((tmp_path / "runner" / "scratch").iterdir())
    with closing(desk.runner(plan)) as resumed:
        assert len(resumed.recovered) == 1
        assert not list((tmp_path / "runner" / "scratch").iterdir())
        interrupted = resumed.run(COMPANY, plan, "interrupted", checkpoint=checkpoint)
        assert interrupted.payload is None
        assert interrupted.receipt["reason"] == "run_interrupted"
        assert resumed.run(COMPANY, plan, "resumed", checkpoint=checkpoint).payload == OUTPUT


def _interrupt_publication(desk: ResearchDesk, plan: StudyPlan, checkpoint: str) -> None:
    with closing(desk.runner(plan)) as runner, pytest.MonkeyPatch.context() as patch:
        retain = runner._retain

        def retain_then_stop(run_id: str, payload: bytes) -> None:
            retain(run_id, payload)
            os._exit(74)

        patch.setattr(runner, "_retain", retain_then_stop)
        runner.run(COMPANY, plan, "pending", checkpoint=checkpoint)


def test_restored_pending_artifact_is_removed_even_with_a_competing_authorized_plan(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(count=2, retain=True)
    fund = desk.plan(tenant="fund", caller=FUND, retain=True)
    with closing(desk.runner(plan)) as runner:
        saved = runner.run(COMPANY, plan, "saved")
        checkpoint = saved.receipt["request_sha256"]
    interrupted = multiprocessing.get_context("fork").Process(
        target=_interrupt_publication, args=(desk, plan, checkpoint)
    )
    interrupted.start()
    interrupted.join(10)
    if interrupted.is_alive():
        interrupted.kill()
        interrupted.join()
        pytest.fail("the synthetic interruption did not reach artifact staging")
    assert interrupted.exitcode == 74
    original = tmp_path / "runner"
    saved_artifact = saved.receipt["run_id"]
    (pending,) = {path.name for path in (original / "artifacts").iterdir()} - {saved_artifact}
    restored_path = tmp_path / "restored"
    shutil.copytree(original, restored_path)
    desk.world.revoke(plan.parents[-1].grant)
    current = desk.world.ledger.audit_checkpoint()
    reads = len(desk.reads)
    with closing(desk.runner(plan, state="restored", authority=desk.authority(checkpoint=current))) as restored:
        assert restored.recovered == (pending,)
        assert not list((restored_path / "scratch").iterdir())
        assert [path.name for path in (restored_path / "artifacts").iterdir()] == [saved_artifact]
        (receipt,) = [item for item in restored._journal.receipts() if item["run_id"] == pending]
        assert (receipt["state"], receipt["reason"], receipt["integration"]) == ("withheld", "run_interrupted", "mock")
        assert "artifact_sha256" not in receipt
        denied("grant_revoked", lambda: restored.reuse(COMPANY, plan, "saved"))
        denied("grant_revoked", lambda: restored.export(COMPANY, plan, "pending", checkpoint=checkpoint))
        denied("grant_revoked", lambda: restored.run(COMPANY, plan, "new", checkpoint=checkpoint))
        assert len(desk.reads) == reads
        funded = restored.run(FUND, fund, "pending")
        assert funded.payload == OUTPUT
        assert desk.reads[reads:] == [fund.parents[0].scope.parent.generation]
        assert {path.name for path in (restored_path / "artifacts").iterdir()} == {
            saved_artifact,
            funded.receipt["run_id"],
        }


def test_data_rights_changing_while_a_result_is_staged_withhold_the_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(retain=True)
    with closing(desk.runner(plan)) as runner:
        retain = runner._retain

        def withdraw(run_id: str, raw: bytes) -> None:
            retain(run_id, raw)
            desk.rights[plan.parents[0].scope.identity()] = frozenset()

        monkeypatch.setattr(runner, "_retain", withdraw)
        output = runner.run(COMPANY, plan, "withheld")
        assert output.receipt["reason"] == "research_use_denied"
        assert output.payload is None
        assert list((tmp_path / "runner" / "artifacts").iterdir()) == []


def test_identical_input_and_target_bytes_under_aliases_are_refused(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(count=2, action="evaluate", final_role="target")
    raw = plan.to_wire()
    raw["parents"][1]["scope"]["parent"]["content_sha256"] = raw["parents"][0]["scope"]["parent"]["content_sha256"]
    denied("research_target_use_denied", lambda: StudyPlan.model_validate_json(canonical_bytes(raw)))


def test_a_revocation_during_input_staging_stops_before_the_guest(tmp_path: Path) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(count=10, retain=True)

    def withdrawal(dataset: DatasetGeneration, limit: int) -> bytes:
        if not desk.reads:
            desk.world.revoke(plan.parents[-1].grant)
        return desk.read(dataset, limit)

    def no_guest(spec: GuestSpec, stop: StopReason) -> GuestResult:
        pytest.fail("the guest started after an input was revoked")

    with closing(desk.runner(plan, read=withdrawal, answer_with=no_guest)) as runner:
        outcome = runner.run(COMPANY, plan, "staging")
    assert outcome.receipt["reason"] == "grant_revoked"
    assert outcome.payload is None
    assert list((tmp_path / "runner" / "scratch").iterdir()) == []


def test_unavailable_authority_during_execution_withholds_the_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = ResearchDesk(tmp_path)
    plan = desk.plan(retain=True)
    authority = desk.authority()

    def unavailable(_: StudyPlan) -> str | None:
        raise sqlite3.OperationalError("synthetic busy authority database")

    def active(spec: GuestSpec, stop: StopReason) -> GuestResult:
        monkeypatch.setattr(authority, "stop", unavailable)
        reason = stop()
        assert reason == "research_authority_unavailable"
        return GuestResult(reason, None)

    with closing(desk.runner(plan, authority=authority, answer_with=active)) as runner:
        outcome = runner.run(COMPANY, plan, "withheld")
        assert outcome.receipt["reason"] == "research_authority_unavailable"
        assert outcome.payload is None
        assert list((tmp_path / "runner" / "artifacts").iterdir()) == []
