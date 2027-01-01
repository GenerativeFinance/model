"""Says what may be claimed about one round of a federated study, and names every condition that is not met.

Deny by default: a claim needs every condition of the groups that `assurance.v1.json` lists for it, and a backend, a
mode or a claim that is not listed there supports nothing. The release is always withheld, because nothing at the
product pin can verify an aggregate.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from functools import cache
from importlib import resources
from typing import Any

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts import format_timestamp, parse_timestamp
from gefi_model.errors import PolicyError
from gefi_model.profiles.protocols.review import gaussian_bounds
from gefi_model.profiles.protocols.study import (
    MIN_KEY,
    Consent,
    Contribution,
    InstitutionView,
    Participant,
    Round,
    StudyAuthority,
    StudyClaim,
    StudyDecision,
    StudyEvidence,
    Unmet,
)

Json = dict[str, Any]
UsedRounds = Mapping[tuple[str, str], str]
"""(study, round) to the commitment of the evidence that was decided on. See `rounds.py`."""


@cache
def matrix() -> Json:
    loaded: Json = json.loads(resources.files(__package__).joinpath("assurance.v1.json").read_text("utf-8"))
    return loaded


class StudyRefused(PolicyError):
    """A refusal with a listed reason. It names no participant and no institution."""

    def __init__(self, code: str) -> None:
        super().__init__(code, matrix()["refusals"][code])


def seconds(timestamp: str) -> int:
    return int(parse_timestamp(timestamp).timestamp())


def stamped(moment: int) -> str:
    return format_timestamp(datetime.fromtimestamp(moment, UTC))


def _unordered(value: Any) -> Any:
    """Every list in these documents is a set, so its order must not change a commitment."""
    if isinstance(value, dict):
        return {key: _unordered(item) for key, item in value.items()}
    if isinstance(value, list):
        return sorted((_unordered(item) for item in value), key=canonical_bytes)
    return value


def commitment(key: bytes, label: str, value: Any) -> str:
    """Keyed, because the metadata of a small cohort could otherwise be found by trying the few possible ones."""
    if len(key) < MIN_KEY:
        raise StudyRefused("study_key_unusable")
    message = b"gefi.model.study-commitment.v1\0" + label.encode() + b"\0" + canonical_bytes(_unordered(value))
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _member_problems(
    authority: StudyAuthority,
    member: Participant,
    consent: Consent | None,
    withdrawn: set[str],
    round_: Round | None,
    now: int,
) -> set[str]:
    """Everything that depends on one participant and on the study alone."""
    found = set()
    study, policy = authority.study, authority.policy
    if policy is not None and member.category not in policy.eligible_categories:
        found.add("participant_not_eligible")
    if consent is None:
        return found | {"consent_missing"}
    if consent.consent_id in withdrawn:
        found.add("consent_withdrawn")
    if consent.attestation is None:
        found.add("consent_unattested")
    if (consent.study_id, consent.purpose, consent.institution) != (study.study_id, study.purpose, member.institution):
        found.add("consent_out_of_scope")
    if not set(study.data_scopes) <= set(consent.data_scopes):
        found.add("consent_out_of_scope")
    if consent.set_revision != authority.participants.revision or (policy and consent.policy_id != policy.policy_id):
        found.add("consent_stale")
    begins, ends = seconds(consent.not_before), seconds(consent.expires_at)
    if not begins <= now < ends or (round_ is not None and not begins <= seconds(round_.opened_at) < ends):
        found.add("consent_not_in_force")
    return found


def _binding(
    authority: StudyAuthority, evidence: StudyEvidence, round_: Round | None, now: int, used: str | None, mine: str
) -> set[str]:
    study, revision, policy = authority.study, authority.participants.revision, authority.policy
    found = set()
    if not seconds(authority.as_of) <= now < seconds(authority.expires_at):
        found.add("authority_expired")
    if evidence.study_id != study.study_id:
        found.add("study_mismatch")
    if round_ is None:
        found.add("round_unknown")
    elif round_.closed_at is None or not seconds(round_.opened_at) <= seconds(round_.closed_at) <= now:
        found.add("round_not_closed")
    if used not in (None, mine):
        found.add("round_reused")
    rows = evidence.contributions
    if any(row.round_id != evidence.round_id for row in rows):
        found.add("round_mismatch")
    named = [evidence.set_revision, *(row.set_revision for row in rows), *([round_.set_revision] if round_ else [])]
    if any(item != revision for item in named):
        found.add("set_revision_mismatch")
    if policy is not None and {evidence.policy_id, round_.policy_id if round_ else policy.policy_id} != {
        policy.policy_id
    }:
        found.add("policy_mismatch")
    models = {evidence.model_version_hash, *(row.model_version_hash for row in rows)}
    models |= {round_.model_version_hash} if round_ else set()
    if models != {study.model_version_hash}:
        found.add("model_version_mismatch")
    if any(row.protocol_version != study.protocol_version for row in rows):
        found.add("protocol_version_mixed")
    return found


def _contributions(roster: Mapping[str, Participant], evidence: StudyEvidence, withdrawn: set[str]) -> set[str]:
    """`withdrawn` holds participants here."""
    sent, dropped = {row.participant: row for row in evidence.contributions}, set(evidence.dropped)
    found = set()
    if not (sent.keys() | dropped) <= roster.keys():
        found.add("participant_out_of_scope")
    if any(name in roster and row.institution != roster[name].institution for name, row in sent.items()):
        found.add("institution_mismatch")
    if sent.keys() & dropped:
        found.add("contribution_ambiguous")
    if roster.keys() - sent.keys() - dropped:
        found.add("contribution_incomplete")
    if sent.keys() & withdrawn:
        found.add("withdrawn_participant_included")
    return found


def _backend(authority: StudyAuthority, evidence: StudyEvidence) -> set[str]:
    claimed = evidence.aggregation
    modes = matrix()["backends"].get(claimed.backend, {}).get("modes", [])
    found = set()
    if not modes:
        found.add("backend_unsupported")
    if claimed.mode not in modes or authority.study.mode != claimed.mode:
        found.add("mode_unsupported")
    if claimed.verification == "failed":
        found.add("verification_failed")
    if claimed.verification == "verified":
        found.add("verification_claim_refused")
    return found


def _cohort(authority: StudyAuthority, roster: Mapping[str, Participant], evidence: StudyEvidence) -> set[str]:
    policy = authority.policy
    if policy is None:
        return {"cohort_policy_unknown"}
    found = set()
    left = [roster[row.participant].institution for row in evidence.contributions if row.participant in roster]
    shares = Counter(left)
    if len(roster) < policy.minimum_participants:
        found.add("cohort_below_policy")
    if len(left) < policy.minimum_contributors:
        found.add("dropout_below_threshold")
    if len(shares) < policy.minimum_institutions:
        found.add("institutions_below_policy")
    if left and max(shares.values()) * 100 > policy.maximum_institution_percent * len(left):
        found.add("institution_dominates")
    if evidence.aggregation.stated_minimum < policy.minimum_contributors:
        found.add("stated_minimum_below_policy")
    return found


def _accounting(authority: StudyAuthority, evidence: StudyEvidence) -> set[str]:
    budget, receipt = authority.privacy_budget, evidence.accounting
    found = set() if budget else {"privacy_budget_unknown"}
    if receipt is None:
        return found | {"accounting_missing"}
    if (receipt.study_id, receipt.round_id, receipt.set_revision) != (
        authority.study.study_id,
        evidence.round_id,
        authority.participants.revision,
    ) or sum(item.round_id == evidence.round_id for item in receipt.exposures) != 1:
        found.add("accounting_mismatch")
    delta, epsilon = float(receipt.delta), float(receipt.epsilon)
    # Replacing one person moves a sum by twice the clipping norm, so the same noise hides half as much.
    share = 2 if receipt.adjacency == "replace_one" else 1
    noise = [float(item.noise_multiplier) / share for item in receipt.exposures]
    if not 0 < delta < 1 or not noise or min(noise) < 0.01:
        found.add("privacy_bound_implausible")
    else:
        exact, _ = gaussian_bounds(noise, delta, [2.0])
        if epsilon < exact - 1e-9:  # A larger value is loose but not wrong, and the budget limits it.
            found.add("privacy_bound_implausible")
    if budget is not None:
        if (receipt.protected_scope, receipt.adjacency, Decimal(receipt.delta)) != (
            budget.protected_scope, budget.adjacency, Decimal(budget.delta),
        ):  # fmt: skip
            found.add("accounting_mismatch")
        if len(receipt.exposures) != budget.exposures_before + 1:
            found.add("accounting_history_incomplete")
        if Decimal(receipt.epsilon) > Decimal(budget.epsilon):
            found.add("privacy_budget_exceeded")
    return found


def _unmet(codes: set[str]) -> tuple[Unmet, ...]:
    listed = matrix()["conditions"]
    return tuple(
        Unmet(code=code, group=group, detail=detail) for code, (group, detail) in listed.items() if code in codes
    )


def evaluate(
    authority: StudyAuthority, evidence: StudyEvidence, *, key: bytes, now: int, used: UsedRounds | None = None
) -> StudyDecision:
    """`now` is Unix seconds. Without `used`, the answer says that nobody checked the round for an earlier decision."""
    mine = commitment(key, "evidence", evidence.to_wire())
    roster = {item.participant: item for item in authority.participants.members}
    consents = {item.participant: item for item in authority.consents}
    withdrawn = {item.consent_id for item in authority.withdrawals}
    round_ = _round(authority, evidence)
    before = None if used is None else used.get((evidence.study_id, evidence.round_id))

    codes = {"assurance_unavailable"} | ({"round_use_unknown"} if used is None else set())
    codes |= _binding(authority, evidence, round_, now, before, mine)
    codes |= _contributions(roster, evidence, {p for p, item in consents.items() if item.consent_id in withdrawn})
    codes |= _backend(authority, evidence)
    codes |= _cohort(authority, roster, evidence)
    codes |= _accounting(authority, evidence)
    for name, member in roster.items():
        codes |= _member_problems(authority, member, consents.get(name), withdrawn, round_, now)
    if not withdrawn <= {item.consent_id for item in authority.consents}:
        codes.add("withdrawal_unmatched")
    approval = authority.study.approval
    if approval is None or now >= seconds(approval.expires_at):
        codes.add("study_approval_missing")

    unmet = _unmet(codes)
    open_groups = {item.group for item in unmet}
    supported = tuple(
        StudyClaim(name)
        for name, groups in matrix()["claims"].items()
        if groups is not None and not open_groups & set(groups)
    )
    ends = [
        seconds(authority.expires_at),
        *(seconds(item.expires_at) for name, item in consents.items() if name in roster),
    ]
    ends += [seconds(approval.expires_at)] if approval else []
    return StudyDecision(
        study_id=authority.study.study_id,
        round_id=evidence.round_id,
        authority_commitment=commitment(key, "authority", authority.to_wire()),
        evidence_commitment=mine,
        matrix_digest=digest(matrix()),
        evaluated_at=stamped(now),
        valid_until=stamped(min(ends)) if now < min(ends) else None,
        strongest_claim=supported[-1] if supported else None,
        supported_claims=supported,
        refused_claims=tuple(sorted(set(evidence.claims) - set(supported))),
        unmet=unmet,
        not_established=tuple(matrix()["not_established"]),
    )


def _round(authority: StudyAuthority, evidence: StudyEvidence) -> Round | None:
    named = (evidence.round_id, authority.study.study_id)
    return next((item for item in authority.rounds if (item.round_id, item.study_id) == named), None)


def check(
    decision: StudyDecision,
    authority: StudyAuthority,
    evidence: StudyEvidence,
    *,
    key: bytes,
    now: int,
    used: UsedRounds | None = None,
) -> None:
    """Decide again on the inputs as they are now. Raises unless the decision is still the answer.

    Any change of a participant, a consent, a withdrawal, the evidence or the rules ends an earlier decision.
    """
    again = evaluate(authority, evidence, key=key, now=seconds(decision.evaluated_at), used=used)
    bound = ("authority_commitment", "evidence_commitment", "matrix_digest")
    if any(getattr(again, name) != getattr(decision, name) for name in bound):
        raise StudyRefused("decision_superseded")
    if again != decision:
        raise StudyRefused("decision_altered")
    if decision.valid_until is None or not seconds(decision.evaluated_at) <= now < seconds(decision.valid_until):
        raise StudyRefused("decision_expired")


def accept_rows(authority: StudyAuthority, institution: str, rows: Sequence[Contribution]) -> tuple[Contribution, ...]:
    """Rows that an authenticated institution hands in. A foreign participant and an invented one look the same."""
    own = {item.participant for item in authority.participants.members if item.institution == institution}
    if not own or any(row.institution != institution or row.participant not in own for row in rows):
        raise StudyRefused("rows_out_of_scope")
    return tuple(rows)


def institution_view(
    authority: StudyAuthority, evidence: StudyEvidence, institution: str, *, key: bytes, now: int
) -> InstitutionView:
    """For an institution that the host authenticated. Nothing in it changes when another institution's data does.

    It therefore names no study-wide result either: that a threshold was missed would say something about the others.
    """
    own = {item.participant: item for item in authority.participants.members if item.institution == institution}
    if not own:
        raise StudyRefused("institution_unknown")
    consents = {item.participant: item for item in authority.consents if item.participant in own}
    named = {item.consent_id for item in consents.values()}
    withdrawn = {item.consent_id for item in authority.withdrawals} & named
    rows = tuple(row for row in evidence.contributions if row.institution == institution)
    dropped = tuple(name for name in evidence.dropped if name in own)
    round_ = _round(authority, evidence)
    codes = _contributions(
        own,
        evidence.model_copy(update={"contributions": rows, "dropped": dropped}),
        {name for name, item in consents.items() if item.consent_id in withdrawn},
    )
    for name, member in own.items():
        codes |= _member_problems(authority, member, consents.get(name), withdrawn, round_, now)
    slice_ = {
        "study": authority.study.to_wire(),
        "set_revision": authority.participants.revision,
        "round": None if round_ is None else round_.to_wire(),
        "members": [item.to_wire() for item in own.values()],
        "consents": [item.to_wire() for item in consents.values()],
        "withdrawn": sorted(withdrawn),
        "rows": [row.to_wire() for row in rows],
        "dropped": sorted(dropped),
    }
    return InstitutionView(
        study_id=authority.study.study_id,
        round_id=evidence.round_id,
        own_commitment=commitment(key, "institution", slice_),
        evaluated_at=stamped(now),
        own_participants=len(own),
        own_contributions=len(rows),
        unmet=_unmet(codes),
    )
