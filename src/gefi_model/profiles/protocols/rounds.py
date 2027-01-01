"""Remembers which rounds were decided, so that no round carries two results, also after a restart."""

from __future__ import annotations

import sqlite3

from gefi_model.ops.common import CHAIN, Refused, stamp
from gefi_model.profiles.protocols.book import TimedBook
from gefi_model.profiles.protocols.eligibility import StudyRefused, evaluate
from gefi_model.profiles.protocols.study import StudyAuthority, StudyDecision, StudyEvidence

ENTRY = "gefi.model.federated-round.v1"


class RoundBook(TimedBook):
    """An append-only file of the host. It holds keyed commitments only.

    As with every such file, note its head elsewhere: a book whose newest entries were cut off looks complete.
    """

    schema = (
        CHAIN
        + "CREATE TABLE used (study_id TEXT, round_id TEXT, evidence TEXT NOT NULL, PRIMARY KEY (study_id, round_id));"
    )

    def used(self, noted_head: str | None = None) -> dict[tuple[str, str], str]:
        """Read from the chain, not from the table that only keeps a round from being entered twice."""
        rounds = [row for row in self.entries(noted_head) if row["contract"] == ENTRY]
        return {(row["study_id"], row["round_id"]): row["evidence"] for row in rounds}

    def decide(
        self, authority: StudyAuthority, evidence: StudyEvidence, *, key: bytes, noted_head: str | None = None
    ) -> StudyDecision:
        """Evaluate and enter the round. Evidence that does not even fit the round leaves the round free."""
        used = self.used(noted_head)
        now = self.now()
        decision = evaluate(authority, evidence, key=key, now=now, used=used)
        if decision.strongest_claim is not None:
            self._enter(decision, previously_committed=(decision.study_id, decision.round_id) in used)

        def answer(at: int) -> object:
            then = evaluate(authority, evidence, key=key, now=at, used=used)
            return then.supported_claims, then.unmet

        self.decided(answer, now)
        return decision

    def _enter(self, decision: StudyDecision, *, previously_committed: bool) -> None:
        with self.write() as conn:
            at = self._checked_at(conn, decision.valid_until)
            if at is not None:
                self._enter_current(conn, decision, at, previously_committed=previously_committed)
        if at is None:
            raise StudyRefused("decision_expired")

    def _enter_current(
        self, conn: sqlite3.Connection, decision: StudyDecision, at: int, *, previously_committed: bool
    ) -> None:
        name = (decision.study_id, decision.round_id)
        row = conn.execute("SELECT evidence FROM used WHERE study_id = ? AND round_id = ?", name).fetchone()
        if row is not None:
            if row[0] != decision.evidence_commitment:  # Another process was faster.
                raise StudyRefused("decision_superseded")
            return
        if previously_committed:
            raise Refused("chain_broken", file=self.path.name)
        seq, previous = self.last(conn)
        conn.execute("INSERT INTO used VALUES (?, ?, ?)", (*name, decision.evidence_commitment))
        self.add(
            conn,
            {
                "contract": ENTRY,
                "seq": seq + 1,
                "previous": previous,
                "at": stamp(at),
                "study_id": decision.study_id,
                "round_id": decision.round_id,
                "evidence": decision.evidence_commitment,
                "decision": decision.digest(),
            },
        )
