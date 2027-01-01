"""Research knowledge: sources, rights, atomic claims and independent admission (issue #4).

Whether a claim may be used is computed when it is read, from the current rights, revisions, reviews, contradictions
and ancestors. Nothing depends on a revocation having been copied everywhere first. `epoch` changes with every recorded
event that can remove something. Expiry and a new policy are not events, so a cache must also check its node.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from gefi_model.canonical import digest
from gefi_model.knowledge.contracts import (
    AdmissionDecision,
    Claim,
    ClaimEvidence,
    ClaimKind,
    Right,
    RightsDecision,
    RightState,
    SourceRevision,
)
from gefi_model.knowledge.holdout import HoldoutGuard, check
from gefi_model.knowledge.policy import (
    ROLES,
    AdmissionPolicy,
    Refused,
    digest_of,
    identifier,
    require,
    rights_for,
    same,
)
from gefi_model.knowledge.storage import Clock, Store, utc_now

SCHEMA = """
CREATE TABLE sources (
  source_id TEXT PRIMARY KEY, system TEXT NOT NULL, alias TEXT NOT NULL, current_revision TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('active', 'revoked'))
) STRICT;
CREATE TABLE revisions (
  source_id TEXT NOT NULL REFERENCES sources, revision TEXT NOT NULL, content_sha256 TEXT,
  observed_at TEXT NOT NULL, fresh_until TEXT NOT NULL, registered_by TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('active', 'revoked')), PRIMARY KEY (source_id, revision)
) STRICT;
CREATE TABLE rights (
  source_id TEXT NOT NULL, revision TEXT NOT NULL, kind TEXT NOT NULL, decision TEXT NOT NULL,
  expires_at TEXT NOT NULL, digest TEXT NOT NULL, decided_at TEXT NOT NULL, PRIMARY KEY (source_id, revision, kind),
  FOREIGN KEY (source_id, revision) REFERENCES revisions
) STRICT;
CREATE TABLE claims (
  claim_id TEXT PRIMARY KEY, digest TEXT NOT NULL, body TEXT, author TEXT NOT NULL, kind TEXT NOT NULL,
  topic TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('candidate', 'admitted', 'rejected', 'superseded', 'revoked')),
  decision TEXT
) STRICT;
CREATE TABLE verifications (
  digest TEXT PRIMARY KEY, claim_id TEXT NOT NULL REFERENCES claims, verifier TEXT NOT NULL,
  evidence_digest TEXT NOT NULL, outcome TEXT NOT NULL CHECK (outcome IN ('confirmed', 'refuted')), at TEXT NOT NULL
) STRICT;
CREATE TABLE contradictions (
  id TEXT PRIMARY KEY, left_id TEXT NOT NULL REFERENCES claims, right_id TEXT NOT NULL REFERENCES claims,
  raised_by TEXT NOT NULL, evidence_digest TEXT NOT NULL,
  resolution TEXT CHECK (resolution IN ('left', 'right', 'compatible')), resolved_by TEXT, CHECK (left_id < right_id)
) STRICT;
CREATE TABLE edges (
  child TEXT NOT NULL, parent TEXT NOT NULL, PRIMARY KEY (child, parent)
) STRICT;
CREATE INDEX edges_by_parent ON edges (parent);
CREATE TABLE derivatives (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, use TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('active', 'revoked'))
) STRICT;
CREATE TABLE tombstones (
  node TEXT PRIMARY KEY, digest TEXT, cause TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
CREATE TABLE epoch (one INTEGER PRIMARY KEY CHECK (one = 1), value INTEGER NOT NULL) STRICT;
INSERT INTO epoch VALUES (1, 0);
"""
IDENTITY = """
CREATE TABLE identity_decisions (proposal_id TEXT PRIMARY KEY, same INTEGER NOT NULL, reviewer TEXT NOT NULL) STRICT;
CREATE TABLE identity_map (record_id TEXT PRIMARY KEY, canonical TEXT NOT NULL) STRICT;
"""

STANDING = {
    ClaimKind.RESEARCH_PROPOSAL: "proposal",
    ClaimKind.ACCEPTED_DECISION: "accepted_decision",
    ClaimKind.IMPLEMENTATION_FACT: "implementation_fact",
    ClaimKind.REPRODUCED_RESULT: "independently_reproduced",
}
DERIVATIVE_KINDS = frozenset({"chunk", "cache", "answer", "lesson", "dataset", "model", "document"})
MAX_DEPTH = 64
NodeCheck = Callable[[str, str], list[str]]
"""`(identity, use) -> problems` for one kind of derivative."""


@dataclass(frozen=True)
class Attached:
    """What the owner of one kind of derivative answers: problems, the present revision, and times of change."""

    problems: NodeCheck
    revision: Callable[[], str]
    changes: Callable[[], Iterable[str]]


class ResearchStore(Store):
    system = "research"
    migrations = (SCHEMA, IDENTITY)

    def __init__(
        self,
        path: Path | str,
        policy: AdmissionPolicy,
        *,
        guard: HoldoutGuard | None = None,
        clock: Clock = utc_now,
        read_only: bool = False,
    ) -> None:
        """Without a guard the store opens, but no claim can be submitted, admitted or served."""
        self.policy, self._guard = policy, guard
        self._attached: dict[str, Attached] = {}
        super().__init__(path, clock=clock, read_only=read_only)

    # Sources and rights

    def register_source(
        self, source: SourceRevision, *, ordered_revision: bool = False, pending_confirmation: bool = False
    ) -> bool:
        """Make one exact revision current; False if nothing changed. Claims on an earlier revision stop being usable.

        A revision may be registered without a digest, so that rights can be decided before any bytes are read. The
        digest is then filled in once. An importer may register a revision pending a confirmed full reading.
        """
        self.policy.check("producers", source.registered_by)
        require(source.observed_at <= self.now, "observed_in_future")
        key = (source.source_id, source.revision)
        with self.transaction():
            known_source = self.row("SELECT * FROM sources WHERE source_id = ?", key[0])
            known = self.row("SELECT * FROM revisions WHERE source_id = ? AND revision = ?", *key)
            require(known_source is None or known_source["state"] == "active", "source_revoked")
            require(known_source is None or known_source["system"] == source.system, "source_identity_conflict")
            if known:
                require(known_source["current_revision"] == key[1], "revision_not_current")
                if source.content_sha256 in (None, known["content_sha256"]):
                    return False
                require(known["content_sha256"] is None, "revision_content_conflict")
                self.db.execute(
                    "UPDATE revisions SET content_sha256 = ? WHERE source_id = ? AND revision = ?",
                    (source.content_sha256, *key),
                )
                detail = {"content_sha256": source.content_sha256}
                self._audit(source.registered_by, "source_content_recorded", "@".join(key), detail)
                return True
            self._not_blocked(f"source:{key[0]}", f"source:{key[0]}@{key[1]}")
            if known_source is None:
                self.db.execute(
                    "INSERT INTO sources VALUES (?, ?, ?, ?, 'active')", (key[0], source.system, source.alias, key[1])
                )
            else:
                prior = known_source["current_revision"]
                # Google-native files use a monotonically increasing version. Binary Drive revision IDs stay opaque.
                if (
                    ordered_revision
                    and source.system == "drive"
                    and all(re.fullmatch(r"v[0-9]{1,20}", r) for r in (prior, key[1]))
                ):
                    require(int(key[1][1:]) > int(prior[1:]), "revision_not_current")
                self.db.execute(
                    "UPDATE sources SET current_revision = ?, alias = ? WHERE source_id = ?",
                    (key[1], source.alias, key[0]),
                )
                self._bump()
            self.db.execute(
                "INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?, 'active')",
                (
                    *key,
                    source.content_sha256,
                    source.observed_at,
                    source.observed_at if pending_confirmation else source.fresh_until,
                    source.registered_by,
                ),
            )
            self._audit(source.registered_by, "source_registered", "@".join(key), {"digest": source.digest()})
        return True

    def confirm_fresh(
        self, source_id: str, revision: str, *, actor: str, fresh_until: str, content_sha256: str | None = None
    ) -> None:
        """Record that a revision was checked again and is still current."""
        self.policy.check("producers", actor)
        require(fresh_until > self.now, "freshness_invalid")
        with self.transaction():
            before = self.row(
                "SELECT r.fresh_until, r.content_sha256 FROM revisions r JOIN sources s USING (source_id)"
                " WHERE r.source_id = ? AND r.revision = ? AND s.current_revision = r.revision"
                " AND r.state = 'active' AND s.state = 'active'",
                source_id,
                revision,
            )
            require(before is not None, "revision_unknown")
            require(content_sha256 is None or before["content_sha256"] == content_sha256, "revision_content_conflict")
            if before["fresh_until"] == fresh_until:
                return
            self.db.execute(
                "UPDATE revisions SET fresh_until = ? WHERE source_id = ? AND revision = ?",
                (fresh_until, source_id, revision),
            )
            self._audit(actor, "source_confirmed", f"{source_id}@{revision}", {"fresh_until": fresh_until})

    def mark_unavailable(
        self, source_id: str, *, actor: str, system: str | None = None, revision: str | None = None
    ) -> None:
        """The source cannot be read any more. Its revisions are stale until someone confirms one again."""
        self.policy.check("producers", actor)
        with self.transaction():
            now = self.now
            changed = self.db.execute(
                "UPDATE revisions SET fresh_until = ? WHERE source_id = ? AND fresh_until > ?"
                " AND (? IS NULL OR revision = ?)"
                " AND (? IS NULL OR EXISTS (SELECT 1 FROM sources s WHERE s.source_id = revisions.source_id"
                " AND s.system = ?))",
                (now, source_id, now, revision, revision, system, system),
            ).rowcount
            if changed:
                self._bump()
                self._audit(actor, "source_unavailable", source_id, {"revision": revision} if revision else None)

    def decide_right(self, decision: RightsDecision) -> str:
        """Record or change one right. Earlier decisions stay in the audit trail."""
        actor = self.policy.check("rights_officers", decision.decided_by)
        require(decision.decided_at <= self.now, "decided_in_future")
        key, identity = (decision.source_id, decision.revision), decision.digest()
        with self.transaction():
            require(self.row("SELECT 1 FROM revisions WHERE source_id = ? AND revision = ?", *key), "revision_unknown")
            old = self.row(
                "SELECT * FROM rights WHERE source_id = ? AND revision = ? AND kind = ?", *key, decision.right
            )
            if old and old["digest"] == identity:
                return identity
            # An old grant that is sent again must not undo a later denial. At the same second, a refusal wins.
            newer = old is None or (decision.decided_at, decision.decision != "granted") >= (old["decided_at"], True)
            require(newer, "decision_outdated")
            self.db.execute(
                "INSERT INTO rights VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET"
                " decision = excluded.decision, expires_at = excluded.expires_at, digest = excluded.digest,"
                " decided_at = excluded.decided_at",
                (*key, decision.right, decision.decision, decision.expires_at, identity, decision.decided_at),
            )
            self._bump()
            detail = {"right": decision.right.value, "decision": decision.decision, "digest": identity}
            self._audit(actor, "right_decided", "@".join(key), detail)
        return identity

    def rights_state(self, source_id: str, revision: str) -> dict[Right, RightState]:
        now, state = self.now, dict[Right, RightState](dict.fromkeys(Right, "absent"))
        for row in self.db.execute(
            "SELECT kind, decision, expires_at FROM rights WHERE source_id = ? AND revision = ?", (source_id, revision)
        ):
            expired = row["decision"] == "granted" and row["expires_at"] <= now
            state[Right(row["kind"])] = "expired" if expired else row["decision"]
        return state

    def source_problems(self, source_id: str, revision: str, use: str, *, system: str | None = None) -> list[str]:
        """Why this exact revision may not be used now. An empty list means it may."""
        needed = rights_for(use)
        row = self.row(
            "SELECT s.state AS source, s.system, s.current_revision, r.state, r.fresh_until FROM revisions r"
            " JOIN sources s USING (source_id) WHERE source_id = ? AND revision = ?",
            source_id,
            revision,
        )
        if row is None:
            return ["source_unknown"]
        if system is not None and row["system"] != system:
            return ["source_identity_conflict"]
        problems = []
        if "revoked" in (row["source"], row["state"]):
            problems.append("source_revoked")
        if row["current_revision"] != revision:
            problems.append("source_revision_changed")
        if row["fresh_until"] <= self.now:
            problems.append("source_stale")
        state = self.rights_state(source_id, revision)
        return problems + [f"right_{state[kind]}_{kind}" for kind in needed if state[kind] != "granted"]

    def rights_digest(self, sources: Iterable[tuple[str, str]]) -> str:
        """The storage, index and retrieval decisions a review relied on. A later change needs a new review."""
        rows: list[object] = []
        for source_id, revision in sorted(set(sources)):
            for kind in rights_for("rag"):
                row = self.row(
                    "SELECT digest FROM rights WHERE source_id = ? AND revision = ? AND kind = ?",
                    source_id,
                    revision,
                    kind,
                )
                rows.append([source_id, revision, kind.value, row["digest"] if row else None])
        return digest(rows)

    # Claims

    def submit(self, claim: Claim) -> str:
        """Store a candidate. The same bytes again change nothing; the same ID for other content is refused."""
        author, claim_id, identity = self.policy.check("producers", claim.author), claim.claim_id, claim.digest()
        require(claim.project == self.policy.project, "project_mismatch")
        require(claim.known_at <= self.now, "known_in_future")
        check(self._guard, claim.statement, claim.confidence.rationale)
        with self.transaction():
            existing = self.row("SELECT digest FROM claims WHERE claim_id = ?", claim_id)
            if existing:
                require(existing["digest"] == identity, "claim_id_conflict")
                return identity
            self._not_blocked(f"claim:{claim_id}")
            for source_id, revision in sources_of(claim.evidence):
                known = self.row("SELECT 1 FROM revisions WHERE source_id = ? AND revision = ?", source_id, revision)
                require(known, "evidence_source_unknown")
            for other in (*claim.derived_from, *claim.supersedes):
                require(self.row("SELECT 1 FROM claims WHERE claim_id = ?", other), "related_claim_unknown")
            self.db.execute(
                "INSERT INTO claims VALUES (?, ?, ?, ?, ?, ?, 'candidate', NULL)",
                (claim_id, identity, claim.canonical().decode(), author, claim.kind, claim.topic),
            )
            for source_id, revision in sources_of(claim.evidence):
                self._edge(f"claim:{claim_id}", f"source:{source_id}@{revision}")
            for parent in claim.derived_from:
                self._edge(f"claim:{claim_id}", f"claim:{parent}")
            detail = {"digest": identity, "kind": claim.kind.value, "origin": claim.origin}
            self._audit(author, "claim_submitted", claim_id, detail)
        return identity

    def verify(
        self, claim_id: str, *, verifier: str, evidence_digest: str, outcome: Literal["confirmed", "refuted"]
    ) -> str:
        """Record an independent check of the claim: a rerun, a Git lookup, or reading the decision record."""
        self.policy.check("verifiers", verifier)
        digest_of(evidence_digest)
        require(outcome in ("confirmed", "refuted"), "outcome_unknown")
        with self.transaction():
            row, claim = self._claim(claim_id)
            require(not same(row["author"], verifier), "verifier_is_author")
            require(not same(getattr(claim.proof, "executor", None), verifier), "verifier_ran_the_result")
            now = self.now
            identity = digest([row["digest"], verifier, evidence_digest, outcome, now])
            self.db.execute(
                "INSERT OR IGNORE INTO verifications VALUES (?, ?, ?, ?, ?, ?)",
                (identity, claim_id, verifier, evidence_digest, outcome, now),
            )
            self._bump()
            self._audit(verifier, f"claim_{outcome}", claim_id, {"digest": identity, "evidence": evidence_digest})
        return identity

    def _verification(self, claim_id: str) -> tuple[Literal["confirmed", "refuted", "absent"], str | None]:
        """A confirmation from a current verifier, unless anyone has refuted the claim."""
        rows = self.db.execute(
            "SELECT digest, outcome, verifier FROM verifications WHERE claim_id = ? ORDER BY at, digest", (claim_id,)
        ).fetchall()
        if any(row["outcome"] == "refuted" for row in rows):
            return "refuted", None
        current = [row["digest"] for row in rows if row["verifier"] in self.policy.verifiers]
        return ("confirmed", current[0]) if current else ("absent", None)

    def decide(
        self, claim_id: str, *, reviewer: str, decision: Literal["admit", "reject"], reason: str
    ) -> AdmissionDecision:
        """Admit or reject. A stale admission can be renewed; a revoked or superseded claim cannot come back."""
        self.policy.check("reviewers", reviewer)
        with self.transaction():
            row, claim = self._claim(claim_id)
            require(not same(row["author"], reviewer), "reviewer_is_author")
            require(row["state"] in ("candidate", "admitted"), "transition_refused")
            verified, verification = self._verification(claim_id)
            if decision == "admit":
                require(verified != "refuted", "claim_refuted")
                require(verified == "confirmed" or not claim.needs_verification, "provisional_until_verified")
                problems = self._content_problems(claim, "rag", set(), 0)
                if problems:
                    raise Refused(problems[0])
                self._supersede(claim, reviewer)
            record = AdmissionDecision(
                subject_id=claim_id,
                subject_digest=row["digest"],
                policy_digest=self.policy.digest(),
                rights_digest=self.rights_digest(sources_of(claim.evidence)),
                verification_digest=verification,
                reviewer=reviewer,
                decision=decision,
                reason=reason,
                decided_at=self.now,
            )
            state = "admitted" if decision == "admit" else "rejected"
            self.db.execute(
                "UPDATE claims SET state = ?, decision = ? WHERE claim_id = ?",
                (state, record.canonical().decode(), claim_id),
            )
            self._bump()
            self._audit(reviewer, f"claim_{state}", claim_id, {"decision": record.digest()})
        return record

    def _supersede(self, claim: Claim, reviewer: str) -> None:
        for old_id in claim.supersedes:
            row, old = self._claim(old_id)
            if row["state"] == "superseded":
                continue
            require(row["state"] == "admitted", "superseded_claim_not_admitted")
            require(old.topic == claim.topic, "supersession_out_of_scope")
            require(not same(old.author, reviewer), "reviewer_is_author")
            # Research may argue against an accepted decision, but only another decision replaces one.
            decision = ClaimKind.ACCEPTED_DECISION
            require(old.kind is not decision or claim.kind is decision, "decision_needs_decision")
            proposal = ClaimKind.RESEARCH_PROPOSAL
            require(claim.kind is not proposal or old.kind is proposal, "proposal_cannot_replace_more")
            self.db.execute("UPDATE claims SET state = 'superseded' WHERE claim_id = ?", (old_id,))
            self._audit(reviewer, "claim_superseded", old_id, {"by": claim.claim_id})

    # Contradictions

    def contradict(self, first: str, second: str, *, actor: str, evidence_digest: str) -> str:
        """Anyone with a role can raise one. Until a reviewer resolves it, the weaker or both sides are withheld."""
        require(any(actor in self.policy.members(role) for role in ROLES), "role_not_authorized")
        require(first != second, "claim_refers_to_itself")
        digest_of(evidence_digest)
        left, right = sorted((first, second))
        identity = digest([left, right, evidence_digest])
        with self.transaction():
            self._author(left)
            self._author(right)
            added = self.db.execute(
                "INSERT OR IGNORE INTO contradictions VALUES (?, ?, ?, ?, ?, NULL, NULL)",
                (identity, left, right, actor, evidence_digest),
            ).rowcount
            if added:
                self._bump()
                self._audit(actor, "contradiction_raised", identity, {"left": left, "right": right})
        return identity

    def resolve(self, contradiction_id: str, *, reviewer: str, upheld: str | None) -> None:
        """`upheld` is the claim that stands, or None when a review finds the two compatible."""
        self.policy.check("reviewers", reviewer)
        with self.transaction():
            row = self.row("SELECT * FROM contradictions WHERE id = ?", contradiction_id)
            require(row and row["resolution"] is None, "contradiction_not_open")
            authors = [self._author(row[side]) for side in ("left_id", "right_id")]
            require(not any(same(reviewer, author) for author in authors), "reviewer_is_author")
            require(upheld in (None, row["left_id"], row["right_id"]), "claim_unknown")
            side = "compatible" if upheld is None else "left" if upheld == row["left_id"] else "right"
            self.db.execute(
                "UPDATE contradictions SET resolution = ?, resolved_by = ? WHERE id = ?",
                (side, reviewer, contradiction_id),
            )
            self._bump()
            self._audit(reviewer, "contradiction_resolved", contradiction_id, {"resolution": side})

    def _disputes(self, claim_id: str) -> list[str]:
        problems = []
        for row in self.db.execute("SELECT * FROM contradictions WHERE ? IN (left_id, right_id)", (claim_id,)):
            mine, other = ("left", row["right_id"]) if row["left_id"] == claim_id else ("right", row["left_id"])
            if row["resolution"] in ("compatible", mine):
                continue
            if row["resolution"]:
                problems.append("contradiction_lost")
                continue
            kinds = [self.row("SELECT kind FROM claims WHERE claim_id = ?", c)["kind"] for c in (claim_id, other)]
            # An accepted decision keeps standing while research argues with it, and is served as contested.
            if not (kinds[0] == ClaimKind.ACCEPTED_DECISION != kinds[1]):
                problems.append("contradiction_open")
        return problems

    # Reading

    def problems(self, claim_id: str, use: str = "rag") -> list[str]:
        """Every reason the claim may not be used for `use` now, including reasons inherited from its ancestors."""
        return self._problems(claim_id, use, set(), 0)

    def _problems(self, claim_id: str, use: str, seen: set[str], depth: int) -> list[str]:
        if claim_id in seen:
            return []
        seen.add(claim_id)
        require(depth < MAX_DEPTH, "derivation_too_deep")
        row = self.row("SELECT * FROM claims WHERE claim_id = ?", claim_id)
        if row is None:
            return ["claim_unknown"]
        if row["state"] != "admitted":
            return [f"claim_{row['state']}"]
        claim = Claim.model_validate_json(row["body"])
        decision = AdmissionDecision.model_validate_json(row["decision"])
        problems = []
        verified, _ = self._verification(claim_id)
        if verified == "refuted":
            problems.append("claim_refuted")
        elif claim.needs_verification and verified != "confirmed":
            problems.append("provisional_until_verified")
        reviewed = (decision.subject_digest, decision.policy_digest, decision.rights_digest)
        if reviewed != (row["digest"], self.policy.digest(), self.rights_digest(sources_of(claim.evidence))):
            problems.append("review_stale")
        return problems + self._disputes(claim_id) + self._content_problems(claim, use, seen, depth)

    def _content_problems(self, claim: Claim, use: str, seen: set[str], depth: int) -> list[str]:
        now, problems = self.now, []
        if self._guard is None:
            problems.append("holdout_guard_unavailable")
        elif self._guard.overlaps(claim.statement) or self._guard.overlaps(claim.confidence.rationale):
            problems.append("holdout_content")  # It may have become protected after admission.
        if claim.valid_from > now:
            problems.append("claim_not_yet_valid")
        if claim.expires_at <= now:
            problems.append("claim_expired")
        for source_id, revision in sources_of(claim.evidence):
            problems += self.source_problems(source_id, revision, use)
        for parent in claim.derived_from:
            inherited = self._problems(parent, use, seen, depth + 1)
            problems += [f"ancestor_{problem.removeprefix('ancestor_')}" for problem in inherited]
        return list(dict.fromkeys(problems))

    def serve(self, *, topic: str | None = None, use: str = "rag") -> dict[str, Any]:
        """Usable claims, each with its standing. Withheld claims are counted by reason and not described."""
        rights_for(use)
        items: list[dict[str, Any]] = []
        withheld: Counter[str] = Counter()
        rows = self.db.execute("SELECT * FROM claims WHERE :t IS NULL OR topic = :t ORDER BY claim_id", {"t": topic})
        for row in rows.fetchall():
            problems = self.problems(row["claim_id"], use)
            if problems:
                withheld[problems[0]] += 1
                continue
            contested = self.row(
                "SELECT 1 FROM contradictions WHERE resolution IS NULL AND ? IN (left_id, right_id)", row["claim_id"]
            )
            claim = Claim.model_validate_json(row["body"])
            items.append({"claim": claim, "standing": STANDING[claim.kind], "contested": contested is not None})
        return {"epoch": self.epoch, "items": items, "withheld": dict(sorted(withheld.items()))}

    def provisional(self, *, topic: str | None = None) -> list[Claim]:
        """Candidates for a reviewer's queue. They are never evidence for an answer."""
        rows = self.db.execute(
            "SELECT body FROM claims WHERE state = 'candidate' AND (:t IS NULL OR topic = :t) ORDER BY claim_id",
            {"t": topic},
        )
        return [Claim.model_validate_json(row["body"]) for row in rows]

    def decision(self, claim_id: str) -> AdmissionDecision | None:
        row = self._claim(claim_id)[0]
        return AdmissionDecision.model_validate_json(row["decision"]) if row["decision"] else None

    # Derivatives and revocation

    @property
    def epoch(self) -> int:
        return int(self.row("SELECT value FROM epoch")["value"])

    def _bump(self) -> None:
        self.db.execute("UPDATE epoch SET value = value + 1")

    def _edge(self, child: str, parent: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO edges VALUES (?, ?)", (child, parent))

    def register_derivative(self, identity: str, *, kind: str, use: str, parents: Iterable[str], actor: str) -> str:
        """Register anything built from knowledge, such as a cache, chunk, lesson, dataset or model.

        Parents are `claim:<id>`, `source:<id>@<revision>` or `<kind>:<id>` of an earlier derivative.
        """
        identifier(identity)
        rights_for(use)
        require(any(actor in self.policy.members(role) for role in ROLES), "role_not_authorized")
        wanted = sorted(set(parents))
        require(kind in DERIVATIVE_KINDS, "derivative_kind_unknown")
        require(wanted, "derivative_needs_parents")
        node = f"{kind}:{identity}"
        with self.transaction():
            for parent in wanted:
                problems = self.node_problems(parent, use)
                if problems:
                    raise Refused("parent_unusable", because=problems[0])
            existing = self.row("SELECT * FROM derivatives WHERE id = ?", node)
            if existing:
                recorded = [r["parent"] for r in self._parents(node)]
                unchanged = existing["state"] == "active" and existing["use"] == use and recorded == wanted
                require(unchanged, "derivative_conflict")
                return node
            self._not_blocked(node)
            self.db.execute("INSERT INTO derivatives VALUES (?, ?, ?, 'active')", (node, kind, use))
            for parent in wanted:
                self._edge(node, parent)
            self._audit(actor, "derivative_registered", node, {"parents": wanted, "use": use})
        return node

    def attach(self, kind: str, owner: Attached) -> None:
        """Let the owner of one kind of derivative answer for it whenever it, or anything built on it, is checked."""
        require(kind in DERIVATIVE_KINDS, "derivative_kind_unknown")
        self._attached[kind] = owner

    def revision(self) -> str:
        """Changes with every write here or in an attached store, and with another policy or guard."""
        return digest({"store": self.audit_head(), **self._authority()})

    def _authority(self) -> dict[str, Any]:
        return {
            "policy": self.policy.digest(),
            "guard": self._guard.digest if self._guard else None,
            "attached": {kind: owner.revision() for kind, owner in self._attached.items()},
        }

    def authority_revision(self) -> str:
        """The policy, guard and attached stores, separate from this store's own audit head."""
        return digest(self._authority())

    def ancestor_sources(self, node: str) -> frozenset[str]:
        """Source IDs behind a registered derivative, including claims derived from other claims."""
        rows = self.db.execute(
            "WITH RECURSIVE a(n) AS (SELECT parent FROM edges WHERE child=? UNION"
            " SELECT e.parent FROM edges e JOIN a ON e.child=a.n) SELECT substr(n, 8) FROM a WHERE n LIKE 'source:%'",
            (node,),
        )
        # Both IDs and revisions allow '@'. Every possible prefix keeps the check conservative.
        return frozenset(name[:i] for (name,) in rows for i, character in enumerate(name) if character == "@")

    def only_unrelated_sources(self, before: str, after: str, watched: frozenset[str]) -> bool:
        """A bounded audit range can rule out a change to these sources. Any other event requires a new check."""
        old = self.row("SELECT seq FROM audit WHERE digest=?", before)
        new = self.row("SELECT seq FROM audit WHERE digest=?", after)
        if old is None or new is None or not 1 <= new["seq"] - old["seq"] <= 256:
            return False
        rows = self.db.execute(
            "SELECT * FROM audit WHERE seq > ? AND seq <= ? ORDER BY seq", (old["seq"], new["seq"])
        ).fetchall()
        if len(rows) != new["seq"] - old["seq"]:
            return False
        previous = before
        for seq, row in enumerate(rows, start=old["seq"] + 1):
            require(self._valid_audit_row(row, seq, previous), "audit_chain_broken")
            previous = row["digest"]
            action, subject = row["action"], row["subject"]
            if action == "revoked" and subject.startswith("source:"):
                subject = subject.removeprefix("source:")
            elif action not in (
                "source_registered",
                "source_content_recorded",
                "source_confirmed",
                "source_unavailable",
                "right_decided",
            ):
                return False
            if any(subject == source or subject.startswith(source + "@") for source in watched):
                return False
        return previous == after

    def changes(self) -> frozenset[str]:
        """Every known time at which a source, a right, a claim or something attached begins or ends by itself."""
        found = {row[0] for row in self.db.execute("SELECT fresh_until FROM revisions")}
        found |= {row[0] for row in self.db.execute("SELECT expires_at FROM rights WHERE decision = 'granted'")}
        for row in self.db.execute(
            "SELECT body ->> 'valid_from', body ->> 'expires_at' FROM claims WHERE state = 'admitted'"
        ):
            found |= set(row)
        for owner in self._attached.values():
            found |= set(owner.changes())
        return frozenset(found)

    def _parents(self, node: str) -> list[Any]:
        return self.db.execute("SELECT parent FROM edges WHERE child = ? ORDER BY parent", (node,)).fetchall()

    def node_problems(self, node: str, use: str | None = None, _depth: int = 0) -> list[str]:
        """Check any node before it is used. A derivative is held to the use it was registered for as well."""
        require(_depth < MAX_DEPTH, "derivation_too_deep")
        require(":" in node, "node_invalid")
        kind, _, identity = node.partition(":")
        if kind == "claim":
            return self.problems(identity, use or "rag")
        if kind == "source":
            source_id, _, revision = identity.rpartition("@")
            return self.source_problems(source_id, revision, use or "rag")
        row = self.row("SELECT * FROM derivatives WHERE id = ?", node)
        if row is None:
            return ["derivative_unknown"]
        if row["state"] == "revoked":
            return ["derivative_revoked"]
        problems: list[str] = []
        if kind == "lesson":
            # Only the experience library knows whether a lesson still holds.
            attached = self._attached.get(kind)
            problems += (
                attached.problems(identity, use or row["use"]) if attached else ["experience_library_unavailable"]
            )
        for edge in self._parents(node):
            for needed in dict.fromkeys((row["use"], use or row["use"])):
                problems += self.node_problems(edge["parent"], needed, _depth + 1)
        return list(dict.fromkeys(problems))

    def descendants(self, node: str) -> list[str]:
        """Everything that rests on a node, directly or not."""
        rows = self.db.execute(
            "WITH RECURSIVE d(n) AS (SELECT child FROM edges WHERE parent = :n UNION"
            " SELECT child FROM edges JOIN d ON parent = n) SELECT n FROM d WHERE n != :n ORDER BY n",
            {"n": node},
        )
        return [row["n"] for row in rows]

    def revoke(self, node: str, *, actor: str, reason: str, purge: bool = False) -> dict[str, Any]:
        """Revoke a source, a source revision, a claim or a derivative, with everything built on it.

        `node` is `source:<id>` for a whole source. `purge` also erases the text of affected claims, and the title of
        a whole source. The tombstone keeps only the digest, the cause and the time. Anyone with a role may revoke a
        derivative, because that can only take something away; sources and claims need a reviewer or a rights officer.
        """
        identifier(reason, "reason_invalid")
        kind, _, identity = node.partition(":")
        allowed = self.policy.reviewers | self.policy.rights_officers
        if kind in DERIVATIVE_KINDS:
            allowed |= self.policy.producers | self.policy.verifiers
        require(actor in allowed, "role_not_authorized")
        with self.transaction():
            whole = kind == "source" and "@" not in identity
            roots = [node]
            if whole:
                closed = self.db.execute(
                    "UPDATE sources SET state = 'revoked' WHERE source_id = ? AND state = 'active'", (identity,)
                ).rowcount
                known = self.row("SELECT 1 FROM sources WHERE source_id = ?", identity)
                require(closed or (purge and known), "node_not_active")
                rows = self.db.execute("SELECT revision FROM revisions WHERE source_id = ?", (identity,)).fetchall()
                roots = [f"source:{identity}@{row['revision']}" for row in rows]
                if purge:
                    self.db.execute("UPDATE sources SET alias = 'withdrawn' WHERE source_id = ?", (identity,))
            changed: dict[str, str | None] = {}
            before = self.db.total_changes
            for root in roots:
                for item in [root, *self.descendants(root)]:
                    changed.update(self._retire(item, purge))
            # Text can still be purged after an earlier revocation that kept it.
            require(changed or whole or (purge and self.db.total_changes > before), "node_not_active")
            at = self.now
            for item, content in changed.items():
                self.db.execute(
                    "INSERT OR IGNORE INTO tombstones VALUES (?, ?, ?, ?, ?)", (item, content, node, reason, at)
                )
            self._bump()
            self._audit(actor, "revoked", node, {"reason": reason, "affected": sorted(changed), "purged": purge})
            return {"epoch": self.epoch, "invalidated": sorted(changed)}

    def block_unseen(self, node: str, *, actor: str, reason: str) -> bool:
        """Remember the withdrawal of something this store does not hold, so that it cannot be added later.

        This matters after an older backup is restored. False if it was blocked before. Use `revoke` for anything the
        store does hold; `revoke` refuses an unknown node, so that a typing error is noticed.
        """
        identifier(reason, "reason_invalid")
        kind, _, identity = node.partition(":")
        require(kind in {"source", "claim", *DERIVATIVE_KINDS}, "node_invalid")
        identifier(identity)
        require(actor in self.policy.reviewers | self.policy.rights_officers, "role_not_authorized")
        source_id, _, revision = identity.rpartition("@")
        with self.transaction():
            if kind == "source" and source_id:
                held = self.row("SELECT 1 FROM revisions WHERE source_id = ? AND revision = ?", source_id, revision)
            else:
                table, column = {"source": ("sources", "source_id"), "claim": ("claims", "claim_id")}.get(
                    kind, ("derivatives", "id")
                )
                key = node if table == "derivatives" else identity
                held = self.row(f"SELECT 1 FROM {table} WHERE {column} = ?", key)  # noqa: S608 - fixed names
            require(held is None, "node_known")
            added = self.db.execute(
                "INSERT OR IGNORE INTO tombstones VALUES (?, NULL, ?, ?, ?)", (node, node, reason, self.now)
            ).rowcount
            if added:
                self._audit(actor, "blocked_unseen", node, {"reason": reason})
        return bool(added)

    def _not_blocked(self, *nodes: str) -> None:
        require(all(self.tombstone(node) is None for node in nodes), "node_withdrawn")

    def _retire(self, node: str, purge: bool) -> dict[str, str | None]:
        kind, _, identity = node.partition(":")
        if kind == "source":
            source_id, _, revision = identity.rpartition("@")
            key = (source_id, revision)
            row = self.row(
                "SELECT content_sha256 FROM revisions WHERE source_id = ? AND revision = ? AND state = 'active'", *key
            )
            self.db.execute(
                "UPDATE revisions SET state = 'revoked' WHERE source_id = ? AND revision = ? AND state = 'active'", key
            )
            return {node: row["content_sha256"]} if row else {}
        if kind == "claim":
            row = self.row("SELECT digest, state FROM claims WHERE claim_id = ?", identity)
            self.db.execute(
                "UPDATE claims SET state = 'revoked' WHERE claim_id = ? AND state != 'revoked'", (identity,)
            )
            if purge:
                self.db.execute("UPDATE claims SET body = NULL WHERE claim_id = ? AND body IS NOT NULL", (identity,))
            return {node: row["digest"]} if row and row["state"] != "revoked" else {}
        changed = self.db.execute(
            "UPDATE derivatives SET state = 'revoked' WHERE id = ? AND state = 'active'", (node,)
        ).rowcount
        return {node: None} if changed else {}

    def tombstone(self, node: str) -> dict[str, Any] | None:
        row = self.row("SELECT * FROM tombstones WHERE node = ?", node)
        return dict(row) if row else None

    def _author(self, claim_id: str) -> str:
        """Works for a purged claim as well, so that a dispute with one can still be closed."""
        row = self.row("SELECT author FROM claims WHERE claim_id = ?", claim_id)
        if row is None:
            raise Refused("claim_unknown")
        return str(row["author"])

    def _claim(self, claim_id: str) -> tuple[Any, Claim]:
        row = self.row("SELECT * FROM claims WHERE claim_id = ?", claim_id)
        if row is None:
            raise Refused("claim_unknown")
        if row["body"] is None:
            raise Refused("claim_purged")
        return row, Claim.model_validate_json(row["body"])


def sources_of(evidence: Iterable[ClaimEvidence]) -> list[tuple[str, str]]:
    return sorted({(item.source_id, item.revision) for item in evidence})
