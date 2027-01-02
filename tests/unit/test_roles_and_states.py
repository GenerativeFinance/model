import factories
import pytest
from harness import make_task

from gefi_model.contracts import AcceptanceCriterion, Principal
from gefi_model.controller.roles import check_roles, decompose, select_writer
from gefi_model.controller.states import TERMINAL, TRANSITIONS, Event, State, next_state
from gefi_model.errors import PolicyError
from gefi_model.policy.checks import check_plan

HUMAN = factories.HUMAN
AGENT = factories.WRITER
CHECK = AcceptanceCriterion(criterion_id="c", statement="Works", check="test", test_id="t")


def test_every_state_and_actor_combination_follows_the_table() -> None:
    allowed = 0
    for state in State:
        for event, rule in TRANSITIONS.items():
            for kind in ("agent", "service", "human"):
                actor = Principal.model_validate({"kind": kind, "id": "x"})
                if state in rule.sources and kind in rule.actors:
                    assert next_state(state, event, actor) is rule.target
                    allowed += 1
                else:
                    with pytest.raises(PolicyError):
                        next_state(state, event, actor)
    assert allowed > 0


def test_only_people_authorize_and_decide_and_finished_tasks_stay_finished() -> None:
    assert all(TRANSITIONS[e].actors == {"human"} for e in (Event.AUTHORIZE, Event.ACCEPT, Event.REJECT))
    assert not any(rule.sources & TERMINAL for rule in TRANSITIONS.values())
    into_accepted = [e for e, rule in TRANSITIONS.items() if rule.target is State.ACCEPTED]
    assert into_accepted == [Event.ACCEPT]


@pytest.mark.parametrize(
    ("path", "role"),
    [("platform/apps/web/src/lib/site", "typescript"), ("platform/services/quant-engine/x.py", "python-quant")],
)
def test_writer_follows_product_ownership(path: str, role: str) -> None:
    assert select_writer(make_task(scope=path)).name == role


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("platform/services/zk-prover", "capability_denied"),
        ("legacy/app", "path_out_of_scope"),
        ("platform", "path_out_of_scope"),
    ],
)
def test_review_only_and_unowned_paths_have_no_writer(path: str, code: str) -> None:
    with pytest.raises(PolicyError) as refused:
        select_writer(make_task(scope=path))
    assert refused.value.code == code


def test_mixed_task_is_split_into_disjoint_children_within_budget() -> None:
    task = factories.rebuild(
        make_task(), allowed_paths=("platform/apps/api", "platform/services/quant-engine", "platform/packages/calc")
    )
    with pytest.raises(PolicyError) as refused:
        select_writer(task)
    assert refused.value.code == "needs_decomposition"
    with pytest.raises(PolicyError) as refused:
        decompose(task, {"typescript": (CHECK,)})
    assert refused.value.code == "acceptance_missing"
    children = decompose(task, {"typescript": (CHECK,), "python-quant": (CHECK,)})
    assert [c.task_id for c in children] == ["task-1/typescript", "task-1/python-quant"]
    assert sorted(p for c in children for p in c.allowed_paths) == sorted(task.allowed_paths)
    assert sum(c.budget.model_tokens for c in children) <= task.budget.model_tokens
    assert [c.budget.max_attempts for c in children] == [1, 1]
    assert decompose(make_task(), {}) == (make_task(),)


def test_decomposition_refuses_to_reserve_an_extra_attempt() -> None:
    task = factories.rebuild(
        make_task(attempts=1), allowed_paths=("platform/apps/api", "platform/services/quant-engine")
    )
    with pytest.raises(PolicyError, match="budget is too small") as refused:
        decompose(task, {"typescript": (CHECK,), "python-quant": (CHECK,)})
    assert refused.value.detail == {"fields": ["max_attempts"]}


def test_plan_roles_are_enforced() -> None:
    task = make_task()
    plan = factories.plan(task)
    check_plan(plan, task)
    check_roles(plan, task)
    propose, test = plan.steps

    def refused(*steps: object) -> str:
        with pytest.raises(PolicyError) as error:
            check_roles(factories.rebuild(plan, steps=steps), task)
        return error.value.code

    def change(step: object, **changes: object) -> object:
        return type(step)(**{**{n: getattr(step, n) for n in type(step).model_fields}, **changes})  # type: ignore[attr-defined]

    assert refused(change(propose, role="python-quant"), test) == "capability_denied"
    assert refused(change(propose, role="wizard"), test) == "not_found"
    assert refused(change(propose, role="reviewer"), test) == "capability_denied"
    assert refused(propose, change(propose, step_id="again")) == "conflict"
