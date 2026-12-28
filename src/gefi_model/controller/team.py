"""Specialists that work on one task together, and the rules that keep them apart.

The controller, its journal and its executors are shared. A specialist is a configuration in `specialists.json`. When an
operator has assigned a team to a plan, the controller itself enforces three rules, also after a restart:

* only the assigned writer gets the lease, and only an assigned specialist gets a grant for its own tools;
* no packet goes to a person before every assigned reviewer gave an opinion on that exact proposal and none objects;
* every condition that a specialist must escalate has an operator's answer.

An opinion approves nothing, and nobody gives one on their own work. The human decision on the packet stays as it was.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from gefi_model.contracts import Capability, Contract, FailureReason, Integration, Principal, Task
from gefi_model.controller.documents import (
    EscalationAnswer,
    Handoff,
    Opinion,
    Proposal,
    SpecialistAgent,
    SpecialistRoster,
    TeamAssignment,
    TeamMember,
)
from gefi_model.controller.journal import Transaction
from gefi_model.controller.roles import ROLES
from gefi_model.controller.states import State
from gefi_model.errors import ContractError, PolicyError, ReasonCode
from gefi_model.paths import covers

if TYPE_CHECKING:
    from gefi_model.controller.engine import Controller

TEAM, OPINION, ANSWER = "team", "opinion", "escalation"
_RISK = ("low", "medium", "high")
_MANIFESTS = ("package.json", "pnpm-lock.yaml", "pyproject.toml", "uv.lock", "Cargo.toml", "Cargo.lock")
_WRITES = Capability.PATCH_PROPOSE


@cache
def roster() -> SpecialistRoster:
    return read_roster(files(__package__).joinpath("specialists.json").read_bytes())


def read_roster(raw: bytes) -> SpecialistRoster:
    """Parse a roster and refuse one that gives a specialist more than its role, or leaves a writer without review."""
    try:
        found = SpecialistRoster.model_validate_json(raw)
    except ValidationError as error:
        first = error.errors(include_url=False, include_input=False)[0]
        raise ContractError("roster_invalid", f"{'.'.join(map(str, first['loc']))}: {first['msg']}") from None
    known = {s.specialist_id: s for s in found.specialists}
    owners: dict[str, str] = {}
    for one in found.specialists:
        problems = []
        roles = [ROLES[name] for name in one.roles if name in ROLES]
        if len(roles) != len(one.roles):
            problems.append("names an unknown role")
        elif set(one.capabilities) - frozenset().union(*(role.capabilities for role in roles)):
            problems.append("has a capability that none of its roles has")
        if any(not any(covers(scope, path) for role in roles for scope in role.paths) for path in one.paths):
            problems.append("writes outside the paths of its roles")
        writes = _WRITES in one.capabilities
        if writes != bool(one.paths) or writes != ("propose_patch" in one.tools):
            problems.append("has to have all of paths, tool and capability to write, or none of them")
        if one.limits.max_attempts > max((role.max_attempts for role in roles), default=0):
            problems.append("has more attempts than its roles")
        if writes and not one.reviewed_by:
            problems.append("writes without a reviewer")
        for name in one.reviewed_by:
            if name == one.specialist_id or name not in known or _WRITES in known[name].capabilities:
                problems.append(f"cannot be reviewed by {name}")
        for path in one.paths:
            if owners.setdefault(path, one.specialist_id) != one.specialist_id:
                problems.append(f"shares {path} with {owners[path]}")
        if problems:
            raise ContractError("roster_invalid", f"{one.specialist_id} {problems[0]}")
    return found


def writer_for(paths: Iterable[str], among: SpecialistRoster | None = None) -> SpecialistAgent:
    """The one specialist whose paths fit best for every path. Mixed work must be decomposed first."""
    found: dict[str, SpecialistAgent] = {}
    for path in paths:
        fits = [(len(p), s) for s in (among or roster()).specialists for p in s.paths if covers(p, path)]
        if not fits:
            raise PolicyError(ReasonCode.PATH_OUT_OF_SCOPE, "no specialist may write this path", detail={"path": path})
        best = max(fits, key=lambda item: item[0])[1]
        found[best.specialist_id] = best
    if len(found) != 1:
        raise PolicyError("needs_decomposition", "the task needs one specialist", detail={"specialists": sorted(found)})
    return next(iter(found.values()))


def raised(member: SpecialistAgent, task: Task, proposal: Proposal, patch: bytes) -> set[str]:
    """Conditions that follow from the documents. No specialist has to notice them, and none can leave them out."""
    limits = member.limits
    found = {
        "risk_above_limit": _RISK.index(task.risk) > _RISK.index(limits.max_risk),
        "too_many_files": len(proposal.changed_paths) > limits.max_files,
        "patch_too_large": len(patch) > limits.max_patch_bytes,
        "attempts_used_up": proposal.attempt >= min(limits.max_attempts, task.budget.max_attempts) > 1,
        "dependency_changed": any(path.rsplit("/", 1)[-1] in _MANIFESTS for path in proposal.changed_paths),
        "data_not_public": task.data_class not in ("public", "synthetic"),
        "model_saw_the_fix": proposal.model is not None and proposal.exposed_to_fix,
    }
    return {name for name, holds in found.items() if holds} & set(member.escalate_when)


@dataclass(frozen=True)
class Standing:
    """What still keeps a proposal from the person who decides."""

    proposal_digest: str
    missing: tuple[str, ...]
    objections: tuple[str, ...]
    open_conditions: tuple[str, ...]
    stopped: bool
    opinions: tuple[Opinion, ...]

    @property
    def clear(self) -> bool:
        return not (self.missing or self.objections or self.open_conditions or self.stopped)


def assigned(tx: Transaction, task_id: str) -> TeamAssignment | None:
    row = tx.sql.execute(
        "SELECT digest FROM permits WHERE task_id = ? AND kind = ? AND withdrawn = 0 ORDER BY rowid DESC LIMIT 1",
        (task_id, TEAM),
    ).fetchone()
    return None if row is None else _read(tx, TeamAssignment, row["digest"])


def current(tx: Transaction, row: sqlite3.Row) -> TeamAssignment | None:
    """The team of a task. A new plan needs a new assignment, because it can ask for other paths and tests."""
    team = assigned(tx, row["task_id"])
    if team is not None and team.plan_digest != row["plan_digest"]:
        raise PolicyError("team_outdated", "the team was assigned to an earlier plan")
    return team


def serving(tx: Transaction, row: sqlite3.Row, among: SpecialistRoster) -> TeamAssignment | None:
    """The team, if every member still serves. The assignment keeps what a specialist was, not that it was withdrawn."""
    team = current(tx, row)
    if team is not None:
        able = {s.specialist_id for s in among.specialists if s.status == "rehearsal"}
        members = {m.specialist.specialist_id for m in (team.writer, *team.reviewers)}
        if gone := sorted(members - able):
            raise PolicyError("specialist_withdrawn", "a specialist was withdrawn", detail={"specialists": gone})
    return team


def require_writer(tx: Transaction, row: sqlite3.Row, holder: Principal, among: SpecialistRoster) -> None:
    team = serving(tx, row, among)
    if team is not None and team.writer.principal != holder:
        raise PolicyError("not_the_writer", "another specialist writes this task")


def require_tools(
    tx: Transaction, row: sqlite3.Row, holder: Principal, tools: Iterable[str], among: SpecialistRoster
) -> None:
    team = serving(tx, row, among)
    if team is None:
        return
    member = next((m for m in (team.writer, *team.reviewers) if m.principal == holder), None)
    if member is None or set(tools) - set(member.specialist.tools):
        raise PolicyError(ReasonCode.CAPABILITY_DENIED, "this specialist does not have these tools")


def require_clear(tx: Transaction, row: sqlite3.Row, among: SpecialistRoster) -> None:
    team = serving(tx, row, among)
    if team is None:
        return
    now = standing(tx, row, team)
    for code, names in (
        ("opinion_missing", now.missing),
        ("objection_open", now.objections),
        ("escalation_stopped", ("operator",) if now.stopped else ()),
        ("escalation_open", now.open_conditions),
    ):
        if names:
            raise PolicyError(code, "the team is not done with this proposal", detail={"open": list(names)})


def require_settled(tx: Transaction, row: sqlite3.Row) -> None:
    """What keeps a packet from a person besides the team: an open question to a specialist, a disputed answer, and
    work on this proposal that was passed on and that nobody took."""
    found = tx.sql.execute(
        "SELECT key FROM effects WHERE task_id = ? AND kind = 'consultation' AND status NOT IN ('done', 'closed')"
        " ORDER BY key",
        (row["task_id"],),
    ).fetchall()
    if found:
        raise PolicyError("consultation_open", "a question is not settled", detail={"open": [f["key"] for f in found]})
    waiting = [
        given["digest"]
        for given in tx.sql.execute(
            "SELECT digest FROM permits WHERE task_id = ? AND kind = 'handoff' AND calls = 0 AND withdrawn = 0"
            " ORDER BY rowid",
            (row["task_id"],),
        ).fetchall()
        if _read(tx, Handoff, given["digest"]).proposal_digest == row["proposal_digest"]
    ]
    if waiting:
        raise PolicyError("handoff_open", "somebody has not taken over their part", detail={"open": waiting})


def drop_questions(tx: Transaction, task_id: str) -> None:
    """Another proposal stands, so nobody waits for these answers. A dispute stays until an operator settles it."""
    tx.sql.execute(
        "UPDATE effects SET status = 'closed' WHERE task_id = ? AND kind = 'consultation'"
        " AND status IN ('ready', 'started', 'needs_person')",
        (task_id,),
    )


def standing(tx: Transaction, row: sqlite3.Row, team: TeamAssignment) -> Standing:
    proposal = _read(tx, Proposal, row["proposal_digest"])
    opinions = tuple(o for o in _all(tx, row, OPINION, Opinion) if o.proposal_digest == row["proposal_digest"])
    said = {o.specialist_id: o for o in opinions}
    conditions = raised(
        team.writer.specialist, _read(tx, Task, row["task_digest"]), proposal, tx.get(proposal.candidate.patch_digest)
    )
    conditions |= {code for o in opinions for code in o.escalations}
    if len({o.verdict for o in opinions}) > 1 and "reviewers_disagree" in team.writer.specialist.escalate_when:
        conditions.add("reviewers_disagree")
    answers = [a for a in _all(tx, row, ANSWER, EscalationAnswer) if a.proposal_digest == row["proposal_digest"]]
    answered = {code for a in answers for code in a.conditions}
    return Standing(
        proposal_digest=row["proposal_digest"],
        missing=tuple(m.specialist.specialist_id for m in team.reviewers if m.specialist.specialist_id not in said),
        objections=tuple(name for name, o in said.items() if o.verdict == "objection"),
        open_conditions=tuple(sorted(conditions - answered)),
        stopped=any(a.answer == "stop" for a in answers),
        opinions=opinions,
    )


def _read[C: Contract](tx: Transaction, kind: type[C], identity: str) -> C:
    return kind.model_validate_json(tx.get(identity))


def _all[C: Contract](tx: Transaction, row: sqlite3.Row, kind: str, what: type[C]) -> list[C]:
    found = tx.sql.execute(
        "SELECT digest FROM permits WHERE task_id = ? AND kind = ? ORDER BY rowid", (row["task_id"], kind)
    )
    return [_read(tx, what, item["digest"]) for item in found.fetchall()]


class TeamDesk:
    """Assign a team, take its opinions and answer its escalations. Every document goes to the controller's journal."""

    def __init__(self, controller: Controller) -> None:
        self._c, self._roster = controller, controller._specialists

    def assign(self, task_id: str, operator: Principal, members: Mapping[str, Principal]) -> TeamAssignment:
        """`members` names the principal of each specialist. The writer follows from the paths of the plan."""
        c = self._c
        c._require_operator(operator)
        known = {s.specialist_id: s for s in self._roster.specialists}
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            if State(row["state"]) not in (State.PLANNED, State.AUTHORIZED) or row["attempt"]:
                raise PolicyError(ReasonCode.CONFLICT, "a team is assigned to a plan, before the first attempt")
            if tx.sql.execute("SELECT 1 FROM leases WHERE task_id = ?", (task_id,)).fetchone():
                raise PolicyError("lease_conflict", "somebody already writes this task")
            writer = writer_for(c._load(tx, Task, row["task_digest"]).allowed_paths, self._roster)
            if unknown := sorted(set(members) - set(known)):
                raise PolicyError(ReasonCode.NOT_FOUND, "unknown specialist", detail={"specialists": unknown})
            if absent := sorted({writer.specialist_id, *writer.reviewed_by} - set(members)):
                raise PolicyError("team_incomplete", "the task needs more specialists", detail={"specialists": absent})
            if any(p.kind == "human" for p in members.values()):
                raise PolicyError("unauthorized_transition", "a specialist is an agent or a service")
            if gone := sorted(name for name in members if known[name].status != "rehearsal"):
                raise PolicyError("specialist_withdrawn", "a specialist was withdrawn", detail={"specialists": gone})
            others = sorted(set(members) - {writer.specialist_id})
            if writers := [name for name in others if _WRITES in known[name].capabilities]:
                raise PolicyError("two_writers", "one task has one writer", detail={"specialists": writers})
            try:
                team = TeamAssignment(
                    task_id=task_id,
                    plan_digest=row["plan_digest"],
                    writer=TeamMember(specialist=writer, principal=members[writer.specialist_id]),
                    reviewers=tuple(TeamMember(specialist=known[n], principal=members[n]) for n in others),
                    assigned_by=operator,
                    assigned_at=c._stamp(tx.now),
                )
            except ValidationError:
                raise PolicyError(ReasonCode.SELF_REVIEW, "every member needs a different identity") from None
            self._keep(tx, row, TEAM, team, "team_assigned", operator)
            return team

    def give(
        self,
        task_id: str,
        reviewer: Principal,
        proposal_digest: str,
        *,
        findings: tuple[FailureReason, ...] = (),
        objection: bool = False,
        escalations: tuple[str, ...] = (),
        evidence: tuple[str, ...] = (),
        integration: Integration = Integration.MOCK,
    ) -> Opinion:
        """Record one opinion on a tested proposal. A second, different one needs a new proposal."""
        c = self._c
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            if State(row["state"]) not in (State.TESTED, State.REVIEWED):
                raise PolicyError(ReasonCode.CONFLICT, "opinions are given on a tested proposal, before the packet")
            if proposal_digest != row["proposal_digest"]:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the proposal changed since it was read")
            team = serving(tx, row, self._roster)
            member = next((m for m in team.reviewers if m.principal == reviewer), None) if team else None
            if member is None:
                raise PolicyError("not_a_reviewer", "this principal does not review the task")
            if unknown := sorted(set(escalations) - set(member.specialist.escalate_when)):
                raise PolicyError(
                    ReasonCode.INVALID_FIELD, "not a condition of this specialist", detail={"codes": unknown}
                )
            name = member.specialist.specialist_id
            opinion = Opinion(
                task_id=task_id,
                proposal_digest=proposal_digest,
                specialist_id=name,
                given_by=reviewer,
                verdict="objection" if objection else "no_objection",
                findings=findings,
                escalations=tuple(sorted(set(escalations))),
                evidence=evidence,
                integration=integration,
                given_at=c._stamp(tx.now),
            )
            for old in _all(tx, row, OPINION, Opinion):
                if (old.proposal_digest, old.specialist_id) == (proposal_digest, name):
                    if old.model_copy(update={"given_at": opinion.given_at}) == opinion:
                        return old
                    raise PolicyError(ReasonCode.CONFLICT, "this specialist already gave another opinion")
            tx.sql.execute("UPDATE tasks SET mock = ? WHERE task_id = ?", (c._mock(row, integration), task_id))
            self._keep(tx, row, OPINION, opinion, "opinion_given", reviewer)
            return opinion

    def answer(
        self,
        task_id: str,
        operator: Principal,
        proposal_digest: str,
        conditions: tuple[str, ...],
        *,
        go_on: bool,
        reason: str,
    ) -> EscalationAnswer:
        """An operator answers exactly the conditions that are open now. This is not the decision on the packet."""
        c = self._c
        c._require_operator(operator)
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            team = current(tx, row)
            if team is None or State(row["state"]) not in (State.TESTED, State.REVIEWED):
                raise PolicyError(ReasonCode.CONFLICT, "nothing is escalated here")
            now = standing(tx, row, team)
            if proposal_digest != now.proposal_digest or set(conditions) != set(now.open_conditions) or not conditions:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the open conditions are not the ones that were read")
            answer = EscalationAnswer(
                task_id=task_id,
                proposal_digest=proposal_digest,
                conditions=tuple(sorted(conditions)),
                answer="go_on" if go_on else "stop",
                reason=reason,
                answered_by=operator,
                answered_at=c._stamp(tx.now),
            )
            self._keep(tx, row, ANSWER, answer, "escalation_answered", operator)
            return answer

    def look(self, task_id: str) -> tuple[TeamAssignment, Standing | None]:
        c = self._c
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            team = current(tx, row)
            if team is None:
                raise PolicyError(ReasonCode.NOT_FOUND, "the task has no team")
            return team, standing(tx, row, team) if row["proposal_digest"] else None

    def _keep(
        self,
        tx: Transaction,
        row: sqlite3.Row,
        kind: Literal["team", "opinion", "escalation"] | str,
        document: Contract,
        event: str,
        actor: Principal,
    ) -> None:
        identity = tx.put(document.canonical())
        refs: list[Any] = [identity]
        tx.sql.execute(
            "INSERT OR IGNORE INTO permits (digest, task_id, kind) VALUES (?, ?, ?)", (identity, row["task_id"], kind)
        )
        self._c._note(tx, row, event, actor, refs)
