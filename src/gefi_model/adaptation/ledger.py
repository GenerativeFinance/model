"""Which portfolio decisions were made from which evidence, and which evidence was taken back (issue #125).

This is a private notebook of proposals. It changes no route: a reviewer signs a decision, and `RouteRegistry` records
what is in use.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from gefi_model.adaptation.evidence import Rights
from gefi_model.adaptation.portfolio import Limits, PortfolioDecision
from gefi_model.adaptation.records import RoutingImport, import_records
from gefi_model.canonical import canonical_bytes, digest
from gefi_model.knowledge.policy import digest_of, identifier, require
from gefi_model.knowledge.storage import Clock, Store, immutable, utc_now

SCHEMA = (
    """
CREATE TABLE decisions (
  generation INTEGER PRIMARY KEY, inputs TEXT NOT NULL, body TEXT NOT NULL, evidence TEXT NOT NULL,
  at TEXT NOT NULL
) STRICT;
CREATE TABLE withdrawn (
  evidence TEXT PRIMARY KEY, reason TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
"""
    + immutable("decisions", "decision_immutable", "generation")
    + immutable("withdrawn", "withdrawal_final", "evidence")
)


class DecisionLedger(Store):
    system = "portfolio"
    migrations = (SCHEMA,)
    recorded = ("decisions", "withdrawn")

    def __init__(self, path: Path | str, *, clock: Clock = utc_now) -> None:
        """A ledger whose rows are not those that were written does not open."""
        super().__init__(path, clock=clock)
        try:
            self.verify_audit()
        except BaseException:
            self.close()
            raise

    def withdrawn(self, evidence: str) -> list[str]:
        found = self.row("SELECT 1 FROM withdrawn WHERE evidence = ?", evidence)
        return ["evidence_withdrawn"] if found else []

    def withdraw(self, evidence: str, *, actor: str, reason: str, unseen: bool = False) -> bool:
        """Final. The same runs stay withdrawn under any date, statement, route or approach. False if done before.

        `evidence` is the digest of the runs that the import printed, or the digest of a record that a decision used.
        Any other digest is refused, because withdrawing nothing would look like success. `unseen` withdraws runs that
        no recorded decision used yet. It has to be their evidence digest then.
        """
        digest_of(evidence)
        identifier(actor), identifier(reason, "reason_invalid")
        with self.transaction():
            known: dict[str, str] = {}
            for row in self.db.execute("SELECT evidence FROM decisions"):
                for runs, record in json.loads(row["evidence"]):
                    known |= {runs: runs, record: runs}
            if self.withdrawn(known.get(evidence, evidence)):
                return False
            require(unseen or evidence in known, "evidence_unknown")
            runs = known.get(evidence, evidence)
            self._append(
                "withdrawn",
                (runs, reason, actor, self.now),
                actor=actor,
                action="evidence_withdrawn",
                subject=runs,
                detail={"reason": reason},
            )
            return True

    def latest(self) -> tuple[PortfolioDecision, list[str]] | None:
        """The newest decision, and why it may no longer be relied on."""
        row = self.row("SELECT * FROM decisions ORDER BY generation DESC LIMIT 1")
        if row is None:
            return None
        lost = [code for runs, _ in json.loads(row["evidence"]) for code in self.withdrawn(runs)]
        decision = PortfolioDecision.model_validate_json(row["body"])
        now = self.now
        if any(place.expires_at is not None and place.expires_at <= now for place in decision.domains):
            lost.append("evidence_expired")
        if now < decision.decided_at:
            lost.append("decision_from_future")
        return decision, list(dict.fromkeys(lost))

    def propose(
        self,
        records: Iterable[object],
        statement: RoutingImport,
        limits: Limits,
        rights: Rights,
        *,
        actor: str,
        record: bool = False,
    ) -> dict[str, Any]:
        """The proposed decision beside the previous one. Only with `record` is it written down, and only if it is new.

        All of it is one transaction, so a withdrawal cannot slip in between the check and the record.
        """
        identifier(actor)
        with self.transaction():
            old = self.row("SELECT * FROM decisions ORDER BY generation DESC LIMIT 1")
            generation = (old["generation"] if old else 0) + 1
            now = self.now

            made = import_records(
                records,
                statement,
                limits,
                rights,
                decision_id=f"routing-{generation}",
                now=now,
                withdrawn=self.withdrawn,
            )
            settled = self.now
            require(
                settled >= now and all(d.expires_at is None or settled < d.expires_at for d in made.decision.domains),
                "evidence_time_changed",
            )
            same_again = old is not None and (old["inputs"], _content(json.loads(old["body"]))) == (
                made.inputs,
                _content(made.decision.to_wire()),
            )
            previous = self.latest()
            decision = previous[0] if previous and same_again else made.decision
            if record and not same_again:
                used = canonical_bytes(sorted([i.identity, i.record_digest] for i in made.measured)).decode()
                body = made.decision.canonical().decode()
                row = (generation, made.inputs, body, used, settled)
                self._append(
                    "decisions",
                    row,
                    actor=actor,
                    action="decision_proposed",
                    subject=str(generation),
                    detail={"inputs": made.inputs, "decision": digest(made.decision.to_wire())},
                )
            return {
                "decision": decision.to_wire(),
                "repeated": same_again,
                "recorded": record or same_again,
                "changes": _changes(previous, decision),
                "report": dict(made.report),
            }


def _content(decision: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in decision.items() if k not in ("decision_id", "decided_at")}


def _changes(previous: tuple[PortfolioDecision, list[str]] | None, decision: PortfolioDecision) -> dict[str, Any]:
    """For each domain, what was proposed before, what is now, and what keeps each more complex route out."""
    before = {d.domain: d for d in previous[0].domains} if previous else {}
    shown: dict[str, Any] = {}
    for place in decision.domains:
        old = before.get(place.domain)
        shown[place.domain] = {
            "previous": old.proposed if old else None,
            "previous_problems": previous[1] if previous else [],
            "proposed": place.proposed,
            "kept_out": {
                row.approach: list(row.reasons)
                for row in place.rows
                if row.outcome == "no_go" and row.reasons != ("not_measured",)
            },
            "not_measured": [row.approach for row in place.rows if row.reasons == ("not_measured",)],
        }
    require(set(shown) >= set(before), "decision_incomplete")
    return shown
