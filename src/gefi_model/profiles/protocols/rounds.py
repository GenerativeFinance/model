"""Remembers which rounds were decided, so that no round carries two results, also after a restart."""

from __future__ import annotations

from gefi_model.ops.common import CHAIN, ChainStore, stamp
from gefi_model.profiles.protocols.eligibility import StudyRefused, evaluate
from gefi_model.profiles.protocols.study import StudyAuthority, StudyDecision, StudyEvidence

ENTRY = "gefi.model.federated-round.v1"


class RoundBook(ChainStore):
    """An append-only file of the host. It holds keyed commitments only.

    As with every such file, note its head elsewhere: a book whose newest entries were cut off looks complete.
    """

    schema = (
        CHAIN
        + "CREATE TABLE used (study_id TEXT, round_id TEXT, evidence TEXT NOT NULL, PRIMARY KEY (study_id, round_id));"
    )

    def used(self, noted_head: str | None = None) -> dict[tuple[str, str], str]:
        """Read from the chain, not from the table that only keeps a round from being entered twice."""
        return {(row["study_id"], row["round_id"]): row["evidence"] for row in self.entries(noted_head)}

    def decide(
        self, authority: StudyAuthority, evidence: StudyEvidence, *, key: bytes, noted_head: str | None = None
    ) -> StudyDecision:
        """Evaluate and enter the round. Evidence that does not even fit the round leaves the round free."""
        used = self.used(noted_head)
        decision = evaluate(authority, evidence, key=key, now=self.clock(), used=used)
        fits = decision.strongest_claim is not None
        if fits and (decision.study_id, decision.round_id) not in used:
            self._enter(decision)
        return decision

    def _enter(self, decision: StudyDecision) -> None:
        name = (decision.study_id, decision.round_id)
        with self.write() as conn:
            row = conn.execute("SELECT evidence FROM used WHERE study_id = ? AND round_id = ?", name).fetchone()
            if row is not None:
                if row[0] != decision.evidence_commitment:  # Another process was faster.
                    raise StudyRefused("decision_superseded")
                return
            seq, previous = self.last(conn)
            conn.execute("INSERT INTO used VALUES (?, ?, ?)", (*name, decision.evidence_commitment))
            self.add(
                conn,
                {
                    "contract": ENTRY,
                    "seq": seq + 1,
                    "previous": previous,
                    "at": stamp(self.clock()),
                    "study_id": decision.study_id,
                    "round_id": decision.round_id,
                    "evidence": decision.evidence_commitment,
                    "decision": decision.digest(),
                },
            )
