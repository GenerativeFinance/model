"""Decides on one round with everything around it: institutions, consent versions, order, backend, earlier rounds.

It starts from `eligibility.evaluate` and can only take claims away. What nobody recorded counts as not met.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from functools import cache
from importlib import resources
from typing import Any

from gefi_model.contracts import parse_timestamp
from gefi_model.profiles.protocols.eligibility import (
    StudyRefused,
    commitment,
    evaluate,
    institution_view,
    matrix,
    seconds,
    stamped,
)
from gefi_model.profiles.protocols.exchange import ProtocolExchange
from gefi_model.profiles.protocols.history import (
    ROUND,
    History,
    Limits,
    StudyBook,
    agreed,
    groups,
    place,
    purpose,
    tag,
    withdrawn_people,
)
from gefi_model.profiles.protocols.overlap import exposes_few
from gefi_model.profiles.protocols.review import review
from gefi_model.profiles.protocols.study import (
    InstitutionView,
    StudyAuthority,
    StudyEvidence,
    Unmet,
)
from gefi_model.profiles.protocols.terms import (
    AssuranceDecision,
    InstitutionPolicy,
    Reproduction,
    RoundPlan,
    RoundRecord,
    StudyTerms,
)

Json = dict[str, Any]
DAY = 24 * 3600
RULES = (
    "assess.py", "book.py", "eligibility.py", "history.py", "overlap.py", "review.py", "expected.py", "shapes.py",
    "study.py", "terms.py", "assurance.v1.json", "capabilities.v1.json", "terms.v1.json",
)  # fmt: skip


@cache
def rules() -> Json:
    loaded: Json = json.loads(resources.files(__package__).joinpath("terms.v1.json").read_text("utf-8"))
    return loaded


@cache
def rules_digest() -> str:
    """Of the files that decide. The same documents under other rules are another decision."""
    folder = resources.files(__package__)
    parts = [[name, hashlib.sha256(folder.joinpath(name).read_bytes()).hexdigest()] for name in RULES]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def set_commitment(authority: StudyAuthority, key: bytes) -> str:
    """The authority gives it to the coordinator when it opens a round. Any other member gives another value."""
    members = [item.to_wire() for item in authority.participants.members]
    return commitment(key, "set", [authority.study.study_id, authority.participants.revision, members])


def _binding(
    authority: StudyAuthority,
    evidence: StudyEvidence,
    terms: StudyTerms,
    record: RoundRecord,
    key: bytes,
    now: int,
) -> set[str]:
    study, found = authority.study.study_id, set()
    if (terms.study_id, terms.authority_commitment) != (study, commitment(key, "authority", authority.to_wire())):
        found.add("terms_mismatch")
    if (record.study_id, record.round_id, record.evidence_digest) != (study, evidence.round_id, evidence.digest()):
        found.add("record_mismatch")
    plan = _plan(terms, evidence.round_id)
    named = {record.aggregation.set_commitment, *([plan.set_commitment] if plan else [])}
    if named != {set_commitment(authority, key)}:
        found.add("set_commitment_mismatch")
    end = _retention_end(authority, evidence, terms)
    if end is not None and now >= end:
        found.add("retention_over")
    return found


def _authority_changes(authority: StudyAuthority, terms: StudyTerms, key: bytes, history: History) -> set[str]:
    study = authority.study.study_id
    newest = history.newest_authority(study)
    withdrawn = {tag(key, study, item.consent_id) for item in authority.withdrawals}
    found = {"authority_superseded"} if newest is not None and newest > seconds(authority.as_of) else set()
    if not history.withdrawn(study) <= withdrawn:
        found.add("withdrawal_undone")
    if _rolled_back(authority, terms, key, history):
        found.add("consent_version_rolled_back")
    if _reworded(authority, terms, key, history):
        found.add("consent_version_reworded")
    return found


def _plan(terms: StudyTerms, round_id: str) -> RoundPlan | None:
    return next((item for item in terms.rounds if item.round_id == round_id), None)


def _retention_end(authority: StudyAuthority, evidence: StudyEvidence, terms: StudyTerms) -> int | None:
    closed = next((item.closed_at for item in authority.rounds if item.round_id == evidence.round_id), None)
    return None if closed is None else seconds(closed) + terms.retention_days * DAY


def _order(
    authority: StudyAuthority, evidence: StudyEvidence, terms: StudyTerms, record: RoundRecord, history: History | None
) -> set[str]:
    plan = _plan(terms, evidence.round_id)
    if plan is None:
        return {"round_not_planned"}
    found = {"round_abandoned"} if plan.abandoned else set()
    earlier = sorted((item for item in terms.rounds if item.number < plan.number), key=lambda item: item.number)
    before = next((item for item in reversed(earlier) if not item.abandoned), None)
    times = {item.round_id: item for item in authority.rounds}
    here, there = times.get(plan.round_id), times.get(before.round_id) if before else None
    if (
        record.number != plan.number
        or [item.number for item in earlier] != list(range(1, plan.number))
        or plan.previous_round != (before.round_id if before else None)
        # The next round begins from the result of the last one, so the last one must have ended.
        or (before is not None and (here is None or there is None or there.closed_at is None
                                    or seconds(there.closed_at) > seconds(here.opened_at)))
    ):  # fmt: skip
        found.add("round_order_broken")
    if (before is None) != (record.previous_evidence is None):
        found.add("round_link_broken")
    if history is not None:
        decided = {item["round_id"]: item for item in history.rounds(authority.study.study_id)}
        if before is not None:
            last = decided.get(before.round_id)
            if last is None:
                found.add("round_skipped")
            elif last["evidence"] != record.previous_evidence:
                found.add("round_link_broken")
        if any(int(item["number"]) > plan.number for item in decided.values()):
            found.add("round_out_of_order")
        if any(item.abandoned and item.round_id in decided for item in terms.rounds):
            found.add("round_order_broken")
    return found


def _backend(
    evidence: StudyEvidence, terms: StudyTerms, record: RoundRecord, exchange: ProtocolExchange | None
) -> set[str]:
    said, found = record.aggregation, set()
    known: Json | None = rules()["backends"].get(said.backend)
    approved = {(item.backend, item.version) for item in terms.backends}
    if (
        known is None
        or said.version not in known["versions"]
        or (said.backend, said.version) not in approved
        or said.backend != evidence.aggregation.backend
        or (exchange is not None and exchange.source_revision != said.version)
    ):
        found.add("backend_version_incompatible")
    if (said.round_id, said.contributors) != (evidence.round_id, len(evidence.contributions)):
        found.add("aggregation_statement_mismatch")
    if exchange is None or exchange.digest() != said.exchange:
        return found | {"protocol_record_missing"}
    verdict = review(exchange)
    if known is None or (exchange.operation, verdict.verdict) != (known["operation"], known["verdict"]):
        found.add("protocol_validation_failed")
    # A run that was accepted has a readable answer with the size of its cohort.
    elif json.loads(exchange.response)["num_clients"] != len(evidence.contributions):
        found.add("aggregation_statement_mismatch")
    return found


def _allowed(
    authority: StudyAuthority, terms: StudyTerms, policy: InstitutionPolicy | None, round_id: str, now: int
) -> set[str]:
    """What depends on one institution's policy and on the study alone, so that the institution may see it."""
    if policy is None:
        return {"institution_policy_missing"}
    found, study = set(), authority.study
    opened = next((seconds(item.opened_at) for item in authority.rounds if item.round_id == round_id), now)
    if seconds(policy.not_before) > min(opened, now) or now >= seconds(policy.expires_at):
        found.add("institution_policy_not_in_force")
    if policy.attestation is None:
        found.add("institution_policy_unattested")
    if study.purpose not in policy.purposes or not set(study.data_scopes) <= set(policy.data_scopes):
        found.add("institution_purpose_refused")
    if not {(i.backend, i.version) for i in terms.backends} <= {(i.backend, i.version) for i in policy.backends}:
        found.add("institution_backend_refused")
    if terms.retention_days > policy.maximum_retention_days:
        found.add("institution_retention_exceeded")
    return found


def _limits(evidence: StudyEvidence, contributors: int, institutions: int, policy: InstitutionPolicy) -> set[str]:
    """What depends on the other institutions too. It belongs in no view."""
    found, receipt = set(), evidence.accounting
    if contributors < policy.minimum_contributors or institutions < policy.minimum_institutions:
        found.add("institution_cohort_unmet")
    if (
        receipt is None
        or Decimal(receipt.epsilon) > Decimal(policy.epsilon)
        or Decimal(receipt.delta) > Decimal(policy.delta)
    ):
        found.add("institution_budget_exceeded")
    return found


def _versions(authority: StudyAuthority, terms: StudyTerms, names: set[str]) -> set[str]:
    """For the consents of these participants. Without a consent, the other rules already say so."""
    given, found = {item.consent_id: item for item in terms.consents}, set()
    for consent in authority.consents:
        if consent.participant not in names:
            continue
        version = given.get(consent.consent_id)
        if version is None:
            found.add("consent_version_unknown")
        elif version.text_version != terms.consent_text_version:
            found.add("consent_version_outdated")
    return found


def _rolled_back(authority: StudyAuthority, terms: StudyTerms, key: bytes, history: History) -> bool:
    study = authority.study.study_id
    given = {item.consent_id: item.record_version for item in terms.consents}
    seen = history.consent_versions(study)
    return any(
        given.get(item.consent_id, 0) < seen.get(tag(key, study, item.participant), 0) for item in authority.consents
    )


def _reworded(authority: StudyAuthority, terms: StudyTerms, key: bytes, history: History) -> bool:
    """The same version of a consent, for something else."""
    study, seen = authority.study.study_id, history.agreed(authority.study.study_id)
    given = {item.consent_id: item for item in terms.consents}
    for consent in authority.consents:
        version = given.get(consent.consent_id)
        if version is not None:
            now = agreed(consent, version.text_version, key)
            if seen.get((tag(key, study, consent.participant), version.record_version), now) != now:
                return True
    return False


def _continued(authority: StudyAuthority, number: int | None, key: bytes, history: History) -> set[str]:
    """What the earlier rounds of this study mean for one that goes on from their results."""
    study, found = authority.study.study_id, set()
    earlier = [i for i in history.rounds(study) if number is None or int(i["number"]) < number]
    if any(item.get("purpose") != purpose(authority, key) for item in earlier):
        found.add("study_purpose_changed")
    gone = withdrawn_people(authority, key)
    if any(gone & item["contributors"].keys() for item in earlier):
        found.add("built_on_withdrawn")
    return found


def _exposures(
    authority: StudyAuthority, evidence: StudyEvidence, number: int | None, key: bytes, history: History
) -> set[str]:
    """Across the study and every other one of the same protected scope. The privacy that a round cost is gone.

    A refused attempt counts as well. Its cost is known once an accounted receipt for the same release lists it.
    """
    receipt, budget = evidence.accounting, authority.privacy_budget
    found: set[str] = set()
    if receipt is None or budget is None:
        return found
    study = authority.study.study_id
    people = groups(key, study, ((item.participant, item.institution) for item in evidence.contributions))
    here = (study, evidence.round_id, frozenset(people))
    now = {item.exposure_id: Decimal(item.noise_multiplier) for item in receipt.exposures}
    own = {item.exposure_id for item in receipt.exposures if item.round_id == evidence.round_id}
    spending = history.spending(study, number)
    known = {here} | {place(item) for item in spending if item["accounted"]}
    for item in spending:
        if item["study_id"] != study and item["scope"] != budget.protected_scope:
            continue
        if not item["accounted"] and (item["contract"] == ROUND or place(item) not in known):
            found.add("exposure_history_incomplete")
            continue
        listed = item["exposures"]
        if not listed.keys() <= now.keys():
            found.add("exposure_history_incomplete")
        if any(now[name] != Decimal(noise) for name, noise in listed.items() if name in now):
            found.add("exposure_history_altered")
        if own & listed.keys() and place(item) != here:
            found.add("exposure_history_altered")  # One release cannot be two.
        if item["accounted"]:
            if (item["scope"], item["adjacency"], Decimal(item["delta"])) != (
                budget.protected_scope, receipt.adjacency, Decimal(receipt.delta),
            ):  # fmt: skip
                found.add("exposure_history_altered")
            elif Decimal(budget.epsilon) > Decimal(item.get("budget") or 0):
                found.add("privacy_budget_raised")
    return found


def limits(authority: StudyAuthority, terms: StudyTerms) -> Limits:
    """The strictest of the study and of its institutions."""
    here = {item.institution for item in authority.participants.members}
    asked = [item for item in (authority.policy, *(i for i in terms.institutions if i.institution in here)) if item]
    return max((i.minimum_contributors for i in asked), default=3), max(
        (i.minimum_institutions for i in asked), default=3
    )


def _overlap(
    authority: StudyAuthority, evidence: StudyEvidence, key: bytes, history: History, terms: StudyTerms | None = None
) -> set[str]:
    """Also with refused attempts, and with the limits that held for earlier rounds."""
    study, policy = authority.study.study_id, authority.policy
    present = groups(key, study, ((item.participant, item.institution) for item in evidence.contributions))
    before = [*history.rounds(study), *history.attempts(study)]
    asked = [tuple(item.get("limits", (3, 3))) for item in before]
    asked += [limits(authority, terms)] if terms and before else []  # The cohort rules look at one round alone.
    asked += [(policy.minimum_contributors, policy.minimum_institutions) if policy else (3, 3)]
    people, institutions = (max(values) for values in zip(*asked, strict=True))
    few = exposes_few([*(item["contributors"] for item in before), present], people, institutions)
    return {"overlap_unchecked"} if few is None else {"overlap_reveals_few"} if few else set()


def _unmet(codes: set[str]) -> tuple[Unmet, ...]:
    return tuple(
        Unmet(code=code, group=group, detail=detail)
        for code, (group, detail) in rules()["conditions"].items()
        if code in codes
    )


def assess(
    authority: StudyAuthority,
    evidence: StudyEvidence,
    terms: StudyTerms,
    record: RoundRecord,
    exchange: ProtocolExchange | None,
    *,
    key: bytes,
    now: int,
    history: History | None = None,
) -> AssuranceDecision:
    """`now` is Unix seconds. Without a history the answer says that nobody compared earlier rounds."""
    mine, study = commitment(key, "evidence", evidence.to_wire()), authority.study.study_id
    changes = _authority_changes(authority, terms, key, history) if history is not None else set()
    head = None if history is None else history.head
    if history is not None:
        current = history
        history = history.before(study, evidence.round_id, mine)
        if history is current or changes == _authority_changes(authority, terms, key, history):
            head = history.head
    base = evaluate(authority, evidence, key=key, now=now, used=None if history is None else history.used())
    roster = {item.participant: item for item in authority.participants.members}
    policies = {item.institution: item for item in terms.institutions}

    codes = _binding(authority, evidence, terms, record, key, now) | changes
    codes |= _order(authority, evidence, terms, record, history)
    codes |= _backend(evidence, terms, record, exchange)
    codes |= _versions(authority, terms, set(roster))
    institutions = {item.institution for item in roster.values()}
    sent = [roster[row.participant].institution for row in evidence.contributions if row.participant in roster]
    contributing_institutions = len(set(sent))
    for institution in institutions:
        policy = policies.get(institution)
        codes |= _allowed(authority, terms, policy, evidence.round_id, now)
        if policy:
            codes |= _limits(evidence, len(sent), contributing_institutions, policy)
    if history is None:
        codes.add("history_unknown")
    else:
        plan = _plan(terms, evidence.round_id)
        number = plan.number if plan else None
        codes |= _continued(authority, number, key, history)
        codes |= _exposures(authority, evidence, number, key, history)
        codes |= _overlap(authority, evidence, key, history, terms)

    unmet = (*base.unmet, *_unmet(codes))
    open_groups = {item.group for item in unmet}
    supported = tuple(
        claim
        for claim in base.supported_claims
        if claim in rules()["claims"] and not open_groups & set(rules()["claims"][claim])
    )
    ends = [seconds(policies[name].expires_at) for name in institutions & policies.keys()]
    ends += [end] if (end := _retention_end(authority, evidence, terms)) is not None else []
    ends += [seconds(base.valid_until)] if base.valid_until else [now]
    return AssuranceDecision(
        study_id=study,
        round_id=evidence.round_id,
        base_decision=base.digest(),
        evidence_commitment=mine,
        evaluated_at=stamped(now),
        valid_until=stamped(min(ends)) if now < min(ends) else None,
        strongest_claim=supported[-1] if supported else None,
        supported_claims=supported,
        refused_claims=tuple(sorted(set(evidence.claims) - set(supported))),
        unmet=unmet,
        reproduction=Reproduction(
            rules_digest=rules_digest(),
            terms_commitment=commitment(key, "terms", terms.to_wire()),
            record_commitment=commitment(key, "record", record.to_wire()),
            exchange_commitment=None if exchange is None else commitment(key, "exchange", exchange.to_wire()),
            history_head=head,
        ),
        not_established=tuple(matrix()["not_established"]),
    )


def decide(
    book: StudyBook,
    authority: StudyAuthority,
    evidence: StudyEvidence,
    terms: StudyTerms,
    record: RoundRecord,
    exchange: ProtocolExchange | None,
    *,
    key: bytes,
) -> AssuranceDecision:
    """Assess with the book and enter the round.

    Evidence that does not fit the round leaves the round free. It is remembered as an attempt, because a run may stand
    behind it: later rounds have to pay for it and are compared with it.
    """
    book.note(authority, terms, key)
    history = book.history()
    now = book.now()
    decision = assess(authority, evidence, terms, record, exchange, key=key, now=now, history=history)
    open_accounting = {item.code for item in decision.unmet if item.group == "accounting"}
    accounted, asked = open_accounting <= {"privacy_budget_exceeded"}, limits(authority, terms)
    if decision.strongest_claim is not None:
        book.enter(
            decision, authority, evidence, record, key, checked_head=history.head, accounted=accounted, limits=asked
        )
    else:
        plan = _plan(terms, evidence.round_id)
        number = plan.number if plan else None
        book.attempt(decision, authority, evidence, number, key, accounted=accounted, limits=asked)

    def answer(at: int) -> object:
        then = assess(authority, evidence, terms, record, exchange, key=key, now=at, history=history)
        return then.supported_claims, then.unmet

    book.decided(answer, now)
    return decision


def reproduce(
    decision: AssuranceDecision,
    authority: StudyAuthority,
    evidence: StudyEvidence,
    terms: StudyTerms,
    record: RoundRecord,
    exchange: ProtocolExchange | None,
    *,
    key: bytes,
    now: int,
    history: History | None = None,
) -> None:
    """Make the decision again from its documents. Raises unless it comes out the same and still holds."""
    at = seconds(decision.evaluated_at)
    then = history
    if history is not None and decision.strongest_claim is None:  # Its own attempt came after it.
        then = history.until(decision.reproduction.history_head)
    again = assess(authority, evidence, terms, record, exchange, key=key, now=at, history=then)
    if (again.reproduction, again.evidence_commitment) != (decision.reproduction, decision.evidence_commitment):
        raise StudyRefused("decision_superseded")
    if again != decision:
        raise StudyRefused("decision_altered")
    if history is not None:
        gone = {tag(key, decision.study_id, item.consent_id) for item in authority.withdrawals}
        newest = history.newest_authority(decision.study_id)
        if newest != seconds(authority.as_of) or not history.withdrawn(decision.study_id) <= gone:
            raise StudyRefused("decision_superseded")
    if decision.valid_until is None or not at <= now < int(parse_timestamp(decision.valid_until).timestamp()):
        raise StudyRefused("decision_expired")


def terms_view(
    authority: StudyAuthority, evidence: StudyEvidence, terms: StudyTerms, institution: str, *, key: bytes, now: int
) -> InstitutionView:
    """`institution_view` with the institution's own policy and consent versions. Nothing in it depends on the others.

    That its own limit on the cohort was missed is left out: it would say how many others took part.
    """
    view = institution_view(authority, evidence, institution, key=key, now=now)
    own = {item.participant for item in authority.participants.members if item.institution == institution}
    consents = {item.consent_id for item in authority.consents if item.participant in own}
    policy = next((item for item in terms.institutions if item.institution == institution), None)
    codes = _allowed(authority, terms, policy, evidence.round_id, now) | _versions(authority, terms, own)
    slice_ = {
        "base": view.own_commitment,
        "policy": None if policy is None else policy.to_wire(),
        "consents": [item.to_wire() for item in terms.consents if item.consent_id in consents],
        "text": terms.consent_text_version,
        "retention": terms.retention_days,
        "backends": [item.to_wire() for item in terms.backends],
    }
    return view.model_copy(
        update={
            "own_commitment": commitment(key, "institution-terms", slice_),
            "unmet": (*view.unmet, *_unmet(codes)),
        }
    )


__all__ = ["assess", "decide", "reproduce", "rules", "set_commitment", "terms_view"]
