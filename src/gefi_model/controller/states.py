"""The task state machine. This table is the only definition of what may follow what, and who may cause it."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from gefi_model.contracts import Principal
from gefi_model.errors import PolicyError, ReasonCode


class State(StrEnum):
    RECEIVED = "received"
    SCOPED = "scoped"
    PLANNED = "planned"
    AUTHORIZED = "authorized"
    PROPOSED = "proposed"
    TESTED = "tested"
    REVIEWED = "reviewed"
    AWAITING_HUMAN = "awaiting_human"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    SUPERSEDED = "superseded"
    FAILED = "failed"


TERMINAL = frozenset({State.ACCEPTED, State.REJECTED, State.CANCELLED, State.TIMED_OUT, State.SUPERSEDED, State.FAILED})
ACTIVE = frozenset(State) - TERMINAL
_WITH_CANDIDATE = frozenset({State.PROPOSED, State.TESTED, State.REVIEWED, State.AWAITING_HUMAN})


class Event(StrEnum):
    SCOPE = "scope"
    PLAN = "plan"
    AUTHORIZE = "authorize"
    PROPOSE = "propose"
    TESTS_PASSED = "tests_passed"
    ATTEMPT_FAILED = "attempt_failed"
    REVIEW_APPROVED = "review_approved"
    HAND_OFF = "hand_off"
    ACCEPT = "accept"
    REJECT = "reject"
    REVISE = "revise"
    CANCEL = "cancel"
    TIME_OUT = "time_out"
    SUPERSEDE = "supersede"
    FAIL = "fail"


@dataclass(frozen=True)
class Rule:
    sources: frozenset[State]
    target: State
    actors: frozenset[str]


_ANYONE = frozenset({"agent", "service", "human"})
_HUMAN = frozenset({"human"})
_SERVICE = frozenset({"service"})
_MACHINE = frozenset({"agent", "service"})

TRANSITIONS: dict[Event, Rule] = {
    Event.SCOPE: Rule(frozenset({State.RECEIVED}), State.SCOPED, _SERVICE),
    # Planning again discards the plan, and with it any authorization.
    Event.PLAN: Rule(frozenset({State.SCOPED, State.PLANNED, State.AUTHORIZED}), State.PLANNED, _SERVICE),
    Event.AUTHORIZE: Rule(frozenset({State.PLANNED, State.AUTHORIZED}), State.AUTHORIZED, _HUMAN),
    Event.PROPOSE: Rule(frozenset({State.AUTHORIZED}), State.PROPOSED, _MACHINE),
    Event.TESTS_PASSED: Rule(frozenset({State.PROPOSED}), State.TESTED, _SERVICE),
    Event.ATTEMPT_FAILED: Rule(frozenset({State.PROPOSED, State.TESTED}), State.AUTHORIZED, _SERVICE),
    Event.REVIEW_APPROVED: Rule(frozenset({State.TESTED}), State.REVIEWED, _SERVICE),
    Event.HAND_OFF: Rule(frozenset({State.REVIEWED}), State.AWAITING_HUMAN, _SERVICE),
    Event.ACCEPT: Rule(frozenset({State.AWAITING_HUMAN}), State.ACCEPTED, _HUMAN),
    Event.REJECT: Rule(frozenset({State.AWAITING_HUMAN}), State.REJECTED, _HUMAN),
    Event.REVISE: Rule(_WITH_CANDIDATE, State.AUTHORIZED, _ANYONE),
    Event.CANCEL: Rule(ACTIVE, State.CANCELLED, _ANYONE),
    Event.TIME_OUT: Rule(ACTIVE, State.TIMED_OUT, _SERVICE),
    Event.SUPERSEDE: Rule(ACTIVE, State.SUPERSEDED, _SERVICE),
    Event.FAIL: Rule(ACTIVE, State.FAILED, _SERVICE),
}


def next_state(current: State, event: Event, actor: Principal) -> State:
    rule = TRANSITIONS[event]
    if current not in rule.sources:
        raise PolicyError(
            ReasonCode.CONFLICT,
            f"cannot {event} a task that is {current}",
            detail={"state": str(current), "event": str(event)},
        )
    if actor.kind not in rule.actors:
        raise PolicyError(
            "unauthorized_transition",
            f"a principal of kind {actor.kind} cannot {event}",
            detail={"event": str(event), "actor_kind": actor.kind},
        )
    return rule.target
