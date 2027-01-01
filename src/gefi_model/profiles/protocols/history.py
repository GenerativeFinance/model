"""What was decided and withdrawn before, across rounds, studies and restarts.

`StudyBook` is an append-only file of the host. Participants and institutions are in it as keyed tags, which show
nothing without the key. As with every such file, note its head elsewhere.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from gefi_model.canonical import digest
from gefi_model.ops.common import CHAIN, Clock, stamp
from gefi_model.profiles.protocols.book import TimedBook
from gefi_model.profiles.protocols.eligibility import StudyRefused, commitment, seconds
from gefi_model.profiles.protocols.study import Consent, StudyAuthority, StudyEvidence
from gefi_model.profiles.protocols.terms import AssuranceDecision, RoundRecord, StudyTerms

ROUND, AUTHORITY = "gefi.model.federated-book-round.v1", "gefi.model.federated-book-authority.v1"
ATTEMPT = "gefi.model.federated-book-attempt.v1"
"""A round for which nothing was supported. Its result may exist all the same, and it cost privacy."""
Json = dict[str, Any]
Limits = tuple[int, int]
"""The fewest contributors and the fewest institutions that anybody of the study asks for."""


def tag(key: bytes, study_id: str, name: str) -> str:
    return commitment(key, "tag", [study_id, name])[:32]


def groups(key: bytes, study_id: str, pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Participant to institution, as tags. Each institution is computed once."""
    listed = list(pairs)
    owners = {owner: tag(key, study_id, owner) for owner in {owner for _, owner in listed}}
    return {tag(key, study_id, person): owners[owner] for person, owner in listed}


def place(item: Json) -> tuple[str, str, frozenset[str]]:
    """A release: which round of which study, and who is in it."""
    return item["study_id"], item["round_id"], frozenset(item["contributors"])


def agreed(consent: Consent, text_version: str | None, key: bytes) -> str:
    """What a participant agreed to. It changes only with a new version of the consent."""
    said = [consent.study_id, consent.institution, consent.purpose, list(consent.data_scopes), text_version]
    return commitment(key, "agreed", said)[:32]


def purpose(authority: StudyAuthority, key: bytes) -> str:
    """What the study is for, and with which data."""
    return commitment(key, "purpose", [authority.study.purpose, list(authority.study.data_scopes)])[:32]


def withdrawn_people(authority: StudyAuthority, key: bytes) -> set[str]:
    gone = {item.consent_id for item in authority.withdrawals}
    return {tag(key, authority.study.study_id, i.participant) for i in authority.consents if i.consent_id in gone}


@dataclass(frozen=True)
class Affected:
    """Rounds that a withdrawal touches. Their numbers are in the order in which they were decided."""

    contributed: tuple[str, ...]
    """The participant is in the result. Stop using it, and run a new round without them."""
    built_on_them: tuple[str, ...]
    """Later rounds, which began from such a result. The same holds for them."""
    only_decide_again: tuple[str, ...]
    """The result does not hold the participant. The decision ended with the record of the authority."""
    refused: tuple[str, ...] = ()
    """Rounds of which a refused attempt held the participant. If it left a result, do not use that either."""


@dataclass(frozen=True)
class History:
    entries: tuple[Json, ...] = ()
    head: str | None = None

    def before(self, study_id: str, round_id: str, evidence: str) -> History:
        """The state in which this very evidence was decided, so that the same decision can be made again."""
        for number, item in enumerate(self.entries):
            if item["contract"] == ROUND and (item["study_id"], item["round_id"], item["evidence"]) == (
                study_id, round_id, evidence,
            ):  # fmt: skip
                return History(self.entries[:number], item["previous"])
        return self

    def rounds(self, study_id: str | None = None) -> list[Json]:
        return [i for i in self.entries if i["contract"] == ROUND and study_id in (None, i["study_id"])]

    def until(self, head: str | None) -> History:
        """The state with this head. Everything, if there was none."""
        for number, item in enumerate(self.entries, 1):
            if digest(item) == head:
                return History(self.entries[:number], head)
        return self

    def attempts(self, study_id: str | None = None) -> list[Json]:
        return [i for i in self.entries if i["contract"] == ATTEMPT and study_id in (None, i["study_id"])]

    def spending(self, study_id: str, number: int | None) -> list[Json]:
        """What was spent or may have been. An attempt at a later round of this study counts once that is reached."""
        attempts = [
            item
            for item in self.attempts()
            if not (item["study_id"] == study_id and number is not None and (item["number"] or 0) > number)
        ]
        return [*self.rounds(), *attempts]

    def used(self) -> dict[tuple[str, str], str]:
        return {(item["study_id"], item["round_id"]): item["evidence"] for item in self.rounds()}

    def _records(self, study_id: str) -> list[Json]:
        return [i for i in self.entries if i["contract"] == AUTHORITY and i["study_id"] == study_id]

    def newest_authority(self, study_id: str) -> int | None:
        return max((item["as_of"] for item in self._records(study_id)), default=None)

    def withdrawn(self, study_id: str) -> set[str]:
        """Tags of consents."""
        return {name for item in self._records(study_id) for name in item["withdrawn"]}

    def consent_versions(self, study_id: str) -> dict[str, int]:
        """The highest version that was seen, by the tag of the participant."""
        found: dict[str, int] = {}
        for item in self._records(study_id):
            for name, version in item["consents"].items():
                found[name] = max(version, found.get(name, 0))
        return found

    def agreed(self, study_id: str) -> dict[tuple[str, int], str]:
        """What was agreed to, by the tag of the participant and the version."""
        return {
            (name, version): item.get("agreed", {}).get(name, "")
            for item in self._records(study_id)
            for name, version in item["consents"].items()
        }

    def affected(self, authority: StudyAuthority, key: bytes) -> Affected:
        """For the withdrawals in this record of the authority. An answer that could miss one is refused."""
        study = authority.study.study_id
        gone = {tag(key, study, item.consent_id) for item in authority.withdrawals}
        if gone - {tag(key, study, item.consent_id) for item in authority.consents} or self.withdrawn(study) - gone:
            raise StudyRefused("withdrawal_untraceable")
        names = withdrawn_people(authority, key)
        rounds = sorted(self.rounds(study), key=lambda item: int(item["number"]))
        hit = [item["round_id"] for item in rounds if names & item["contributors"].keys()]
        first = next((n for n, item in enumerate(rounds) if item["round_id"] in hit), len(rounds))
        later = [item["round_id"] for item in rounds[first:] if item["round_id"] not in hit]
        tried = dict.fromkeys(i["round_id"] for i in self.attempts(study) if names & i["contributors"].keys())
        return Affected(tuple(hit), tuple(later), tuple(item["round_id"] for item in rounds[:first]), tuple(tried))


class StudyBook(TimedBook):
    schema = (
        CHAIN + "CREATE TABLE decided (study_id TEXT, round_id TEXT, evidence TEXT NOT NULL, "
        "PRIMARY KEY (study_id, round_id));"
    )

    def __init__(self, *args: Any, clock: Clock, noted_head: str | None = None) -> None:
        super().__init__(*args, clock=clock)
        self.noted_head = noted_head

    def history(self) -> History:
        entries = self.entries(self.noted_head)
        return History(tuple(entries), digest(entries[-1]) if entries else None)

    def note(self, authority: StudyAuthority, terms: StudyTerms, key: bytes) -> bool:
        """Remember what this record withdraws, also when no round is decided. A record of the past adds nothing."""
        study, as_of = authority.study.study_id, seconds(authority.as_of)
        versions = {item.consent_id: item.record_version for item in terms.consents}
        texts = {item.consent_id: item.text_version for item in terms.consents}
        with self.write() as conn:
            history = History(tuple(self.entries(self.noted_head)))
            newest = history.newest_authority(study)
            if as_of > self._now(conn) or (newest is not None and as_of < newest):
                return False
            known, seen = history.consent_versions(study), history.withdrawn(study)
            gone = sorted({tag(key, study, item.consent_id) for item in authority.withdrawals} - seen)
            given = {
                tag(key, study, item.participant): versions[item.consent_id]
                for item in authority.consents
                if item.consent_id in versions
            }
            given = {name: version for name, version in given.items() if version > known.get(name, 0)}
            if newest == as_of and not gone and not given:
                return False
            said = {
                name: agreed(item, texts.get(item.consent_id), key)
                for item in authority.consents
                if (name := tag(key, study, item.participant)) in given
            }
            self._append(conn, {"contract": AUTHORITY, "study_id": study, "as_of": as_of, "withdrawn": gone,
                                "consents": given, "agreed": said})  # fmt: skip
            return True

    def _append(self, conn: Any, body: Json, *, at: int | None = None) -> None:
        seq, previous = self.last(conn)
        self.add(
            conn, body | {"seq": seq + 1, "previous": previous, "at": stamp(self._now(conn) if at is None else at)}
        )

    def require_current(self, decision: AssuranceDecision, *, checked_head: str | None) -> None:
        """Recheck an offline replay just before returning it to the caller."""
        with self.write() as conn:
            if self.last(conn)[1] != checked_head:
                raise StudyRefused("decision_superseded")
            at = self._checked_at(conn, decision.valid_until)
        if at is None:
            raise StudyRefused("decision_expired")

    def enter(
        self,
        decision: AssuranceDecision,
        authority: StudyAuthority,
        evidence: StudyEvidence,
        record: RoundRecord,
        key: bytes,
        *,
        checked_head: str | None,
        accounted: bool,
        limits: Limits = (3, 3),
    ) -> None:
        """Nothing may have been written between the look at the history and this."""
        name = (decision.study_id, decision.round_id)
        with self.write() as conn:
            head = self.last(conn)[1]
            if head != checked_head:
                raise StudyRefused("decision_superseded")
            row = conn.execute("SELECT evidence FROM decided WHERE study_id = ? AND round_id = ?", name).fetchone()
            if (row is None and head != decision.reproduction.history_head) or (
                row is not None and row[0] != decision.evidence_commitment
            ):
                raise StudyRefused("decision_superseded")
            body = None if row is not None else _body(decision, authority, evidence, key, accounted, limits)
            at = self._checked_at(conn, decision.valid_until)
            if at is not None and body is not None:
                conn.execute("INSERT INTO decided VALUES (?, ?, ?)", (*name, decision.evidence_commitment))
                self._append(conn, body | {"contract": ROUND, "number": record.number}, at=at)
        if at is None:
            raise StudyRefused("decision_expired")

    def attempt(
        self,
        decision: AssuranceDecision,
        authority: StudyAuthority,
        evidence: StudyEvidence,
        number: int | None,
        key: bytes,
        *,
        accounted: bool,
        limits: Limits,
    ) -> None:
        """Remember a round for which nothing was supported. `number` is the one that the authority planned."""
        body = _body(decision, authority, evidence, key, accounted, limits) | {"contract": ATTEMPT, "number": number}
        with self.write() as conn:
            history = History(tuple(self.entries(self.noted_head)))
            same = [
                i for i in (*history.rounds(), *history.attempts(body["study_id"])) if i["evidence"] == body["evidence"]
            ]
            if any(item["accounted"] >= accounted for item in same):
                return
            if self.last(conn)[1] != decision.reproduction.history_head:
                raise StudyRefused("decision_superseded")
            self._append(conn, body)


def _body(
    decision: AssuranceDecision,
    authority: StudyAuthority,
    evidence: StudyEvidence,
    key: bytes,
    accounted: bool,
    limits: Limits,
) -> Json:
    study, receipt, budget = decision.study_id, evidence.accounting, authority.privacy_budget
    return {
        "study_id": study,
        "round_id": decision.round_id,
        "evidence": decision.evidence_commitment,
        "decision": decision.digest(),
        "purpose": purpose(authority, key),
        "limits": list(limits),
        "contributors": groups(key, study, ((i.participant, i.institution) for i in evidence.contributions)),
        "scope": budget.protected_scope if budget else None,
        "budget": budget.epsilon if budget else None,
        "adjacency": receipt.adjacency if receipt else None,
        "delta": receipt.delta if receipt else None,
        "exposures": {i.exposure_id: i.noise_multiplier for i in receipt.exposures} if receipt else {},
        "accounted": accounted,
    }
