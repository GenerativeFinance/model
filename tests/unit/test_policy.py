from typing import Any

import factories
import pytest
from factories import SCOPE, budget, rebuild

from gefi_model.config import Settings
from gefi_model.contracts import Capability, Plan, parse_timestamp
from gefi_model.errors import PolicyError
from gefi_model.policy.checks import check_plan, check_request, check_result, check_review, check_task

NOW = parse_timestamp(factories.T0)
AFTER = parse_timestamp(factories.LATER)


def refused(call: Any, *args: Any) -> str:
    with pytest.raises(PolicyError) as error:
        call(*args)
    return error.value.code


def with_step(plan: Plan, index: int, **changes: Any) -> Plan:
    steps = list(plan.steps)
    old = steps[index]
    steps[index] = type(old)(**{**{n: getattr(old, n) for n in type(old).model_fields}, **changes})
    return rebuild(plan, steps=tuple(steps))


def test_a_consistent_set_of_documents_passes() -> None:
    task, plan, request = factories.task(), factories.plan(), factories.request()
    check_task(task, Settings(), NOW)
    check_plan(plan, task)
    check_request(request, task, plan, NOW)
    check_result(factories.result(request), request)
    check_review(factories.review(), factories.execution(), factories.candidate(), NOW)


def test_task_limits() -> None:
    task = factories.task()
    assert refused(check_task, rebuild(task, repo="Someone/else"), Settings(), NOW) == "repository_denied"
    assert refused(check_task, rebuild(task, budget=budget(cost_microusd=1)), Settings(), NOW) == "budget_exceeded"
    assert refused(check_task, task, Settings(), AFTER) == "expired"


def test_a_plan_cannot_widen_its_task() -> None:
    task, plan = factories.task(), factories.plan()
    wider = with_step(plan, 0, capabilities=(Capability.PATCH_PROPOSE, Capability.MODEL_INFER))
    assert refused(check_plan, wider, task) == "capability_denied"
    assert refused(check_plan, with_step(plan, 0, paths=("platform/apps",)), task) == "path_out_of_scope"
    assert refused(check_plan, with_step(plan, 0, paths=(SCOPE + "-other",)), task) == "path_out_of_scope"
    assert refused(check_plan, with_step(plan, 0, budget=budget(memory_mb=4096)), task) == "budget_exceeded"
    together = with_step(plan, 0, budget=budget())
    assert refused(check_plan, together, task) == "budget_exceeded"
    assert refused(check_plan, plan, rebuild(task, title="Changed after planning")) == "identity_mismatch"


def test_a_request_must_match_its_plan_step() -> None:
    task, plan, request = factories.task(), factories.plan(), factories.request()

    def code(**changes: Any) -> str:
        return refused(check_request, rebuild(request, **changes), task, plan, NOW)

    assert code(base_sha="b" * 40) == "identity_mismatch"
    assert code(plan_digest="0" * 64) == "identity_mismatch"
    assert code(step_id="absent") == "identity_mismatch"
    assert code(step_id="propose") == "capability_denied"
    assert code(budget=budget()) == "budget_exceeded"
    assert code(attempt=3) == "budget_exceeded"
    write = {"step_id": "propose", "capability": Capability.PATCH_PROPOSE}
    assert code(**write, write_paths=("platform/apps/api/src/index.ts",)) == "path_out_of_scope"
    assert refused(check_request, request, task, plan, parse_timestamp(factories.T1)) == "expired"


def test_a_result_must_answer_the_exact_request() -> None:
    request = factories.request()
    other = rebuild(request, attempt=2)
    assert refused(check_result, factories.result(request), other) == "identity_mismatch"


def test_a_review_covers_one_exact_candidate() -> None:
    execution, review, candidate = factories.execution(), factories.review(), factories.candidate()
    changed = factories.candidate(patch_digest="0" * 64)
    assert refused(check_review, review, execution, changed, NOW) == "identity_mismatch"
    assert refused(check_review, review, rebuild(execution, attempt=2), candidate, NOW) == "identity_mismatch"
    assert refused(check_review, review, execution, candidate, AFTER) == "expired"
    # The receipt names a false proposer in order to look independent.
    lying = rebuild(review, proposer=factories.HUMAN, reviewer=factories.WRITER)
    assert refused(check_review, lying, execution, candidate, NOW) == "identity_mismatch"
