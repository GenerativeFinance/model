"""Admit, serve and withdraw repair lessons.

A lesson needs four things from different people: a repair that was reproduced, an independent rerun of its regression
test, a probe that brings the stated cause back and makes the test fail again, and a reviewer's decision.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.contracts import EvidenceReference
from gefi_model.contracts.common import DataClass, EvidenceClass, Integration
from gefi_model.contracts.evidence import ReceiptLocator
from gefi_model.experience.contracts import Lesson
from gefi_model.experience.receipts import Repair, Replay, read_repair, read_replay
from gefi_model.knowledge.contracts import AdmissionDecision
from gefi_model.knowledge.holdout import HoldoutGuard, check, fingerprint, near
from gefi_model.knowledge.policy import ROLES, Refused, digest_of, identifier, require, same
from gefi_model.knowledge.research import Attached, ResearchStore
from gefi_model.knowledge.storage import Clock, Store, utc_now
from gefi_model.ports import RetrievedSource

SCHEMA = """
CREATE TABLE lessons (
  lesson_id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, body TEXT NOT NULL, author TEXT NOT NULL,
  repair_key TEXT NOT NULL, failure_key TEXT NOT NULL, cause TEXT NOT NULL, fixing_revision TEXT NOT NULL,
  receipt TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('candidate', 'admitted', 'rejected', 'withdrawn')),
  decision TEXT
) STRICT;
CREATE UNIQUE INDEX one_live_lesson_per_cause ON lessons (repair_key, cause) WHERE state IN ('candidate', 'admitted');
CREATE TABLE checks (
  digest TEXT PRIMARY KEY, lesson_id TEXT NOT NULL REFERENCES lessons, kind TEXT NOT NULL CHECK (kind IN ('rerun',
  'probe')), verifier TEXT NOT NULL, outcome TEXT NOT NULL CHECK (outcome IN ('confirmed', 'refuted')),
  receipt TEXT NOT NULL, patch_digest TEXT, at TEXT NOT NULL
) STRICT;
CREATE TABLE negatives (
  digest TEXT PRIMARY KEY, failure_key TEXT NOT NULL, fixing_revision TEXT NOT NULL, note TEXT NOT NULL,
  receipt TEXT NOT NULL, recorded_by TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
CREATE TABLE revoked_evidence (digest TEXT PRIMARY KEY, reason TEXT NOT NULL, at TEXT NOT NULL) STRICT;
CREATE TABLE notes (
  note_id TEXT PRIMARY KEY, node TEXT NOT NULL, body TEXT NOT NULL, lessons TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
"""
REGRESSIONS = """
CREATE TABLE regressions (
  digest TEXT PRIMARY KEY, lesson_id TEXT NOT NULL REFERENCES lessons, revision TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK (outcome IN ('passed', 'failed')), recorded_by TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
"""
LOOKUP = """
CREATE INDEX lesson_failure ON lessons (failure_key);
CREATE INDEX lesson_checks ON checks (lesson_id);
CREATE INDEX negative_failure ON negatives (failure_key);
"""


@dataclass(frozen=True)
class CodeState:
    """The code someone is working on. Digests come from the repository index, at one exact commit."""

    revision: str
    symbols: Mapping[tuple[str, str], str]
    dependencies: Mapping[str, str]


@dataclass(frozen=True)
class Match:
    """An applicable lesson with the reasons it was chosen, and the case for which it would be wrong."""

    lesson: Lesson
    relation: Literal["defect_present", "already_repaired"]
    why_similar: tuple[str, ...]
    counterexample: str
    node: str
    decision: AdmissionDecision


@dataclass(frozen=True)
class Retrieval:
    matches: tuple[Match, ...]
    withheld: dict[str, int] = field(default_factory=dict)


def _failure_key(run: Replay) -> str:
    return digest([run.target, run.revision])


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"\w+", text.casefold()) if len(word) > 3}


class ExperienceLibrary(Store):
    system = "experience"
    migrations = (SCHEMA, REGRESSIONS, LOOKUP)

    def __init__(
        self, path: Path | str, research: ResearchStore, *, guard: HoldoutGuard | None, clock: Clock = utc_now
    ) -> None:
        self._research, self.policy, self._guard = research, research.policy, guard
        super().__init__(path, clock=clock)
        research.attach("lesson", Attached(self._own_problems, self._revision, self._changes))

    # Candidates

    def _screen(self, repair: Repair, family: str | None, *texts: str) -> None:
        """Nothing that touches a protected task may enter, not even as a candidate."""
        guard = self._guard
        check(guard, *texts)
        require(
            guard and not any(guard.knows_digest(item) for item in {repair.digest, *repair.components}),
            "holdout_content",
        )
        require(guard and (family is None or not guard.knows_family(family)), "holdout_family")

    def propose(self, lesson: Lesson, receipt: Any, *, integration: Integration = Integration.MOCK) -> str:
        """Store a candidate. The receipt must belong to it; a merged pull request is not enough to be admitted.

        `integration` comes from whoever read the evidence, for example `from_model_receipts`, and not from the author.
        """
        require(lesson.integration is integration, "integration_unproven")
        self.policy.check("producers", lesson.author)
        require(lesson.project == self.policy.project, "project_mismatch")
        require(lesson.known_at <= self.now, "known_in_future")
        repair = read_repair(receipt)
        self._screen(repair, lesson.family, canonical_bytes(lesson.to_wire()).decode(), *_texts(lesson))
        failed = [item.evidence_digest for item in lesson.failed_approaches]
        require(self._guard and not any(self._guard.knows_digest(item) for item in failed), "holdout_content")
        require(repair.digest == lesson.receipt_digest, "receipt_digest_mismatch")
        require(repair.state != "unsuccessful_repair", "repair_unsuccessful")
        fixed = repair.after.revision if repair.after else repair.candidate_revision
        cited = (repair.before.revision, fixed, repair.before.target["path"])
        require(cited == (lesson.failing_revision, lesson.fixing_revision, lesson.regression_test), "receipt_mismatch")
        require(repair.cause in (None, lesson.cause.category), "receipt_cause_mismatch")
        identity, repair_key = lesson.digest(), digest([repair.before.target, repair.before.revision, fixed])
        with self.transaction():
            existing = self.row("SELECT digest FROM lessons WHERE lesson_id = ?", lesson.lesson_id)
            if existing:
                require(existing["digest"] == identity, "lesson_id_conflict")
                return identity
            twin = self.row(
                "SELECT lesson_id FROM lessons WHERE repair_key = ? AND cause = ? AND state IN ('candidate',"
                " 'admitted')",
                repair_key,
                lesson.cause.category,
            )
            if twin:
                raise Refused("lesson_duplicate", of=twin["lesson_id"])
            for row in self.db.execute("SELECT lesson_id, body FROM lessons WHERE state = 'rejected'").fetchall():
                if _substance(Lesson.model_validate_json(row["body"])) == _substance(lesson):
                    raise Refused("lesson_rejected_before", of=row["lesson_id"])
            self.db.execute(
                "INSERT INTO lessons VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', NULL)",
                (
                    lesson.lesson_id,
                    identity,
                    lesson.canonical().decode(),
                    lesson.author,
                    repair_key,
                    _failure_key(repair.before),
                    lesson.cause.category,
                    fixed,
                    canonical_bytes(receipt).decode(),
                ),
            )
            detail = {"digest": identity, "receipt": repair.digest, "origin": lesson.origin}
            self._audit(lesson.author, "lesson_proposed", lesson.lesson_id, detail)
        return identity

    def record_failure(self, receipt: Any, *, actor: str, note: str) -> str:
        """Keep a repair that did not work. Reviewers can see it, and it is never served as a lesson."""
        self.policy.check("producers", actor)
        repair = read_repair(receipt)
        self._screen(repair, None, note)
        require(repair.state == "unsuccessful_repair" and repair.after, "repair_not_unsuccessful")
        assert repair.after is not None  # noqa: S101 - for the type checker; required above
        with self.transaction():
            added = self.db.execute(
                "INSERT OR IGNORE INTO negatives VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    repair.digest,
                    _failure_key(repair.before),
                    repair.after.revision,
                    note,
                    canonical_bytes(receipt).decode(),
                    actor,
                    self.now,
                ),
            ).rowcount
            if added:
                self._audit(actor, "failed_repair_recorded", repair.digest)
        return repair.digest

    def negatives(self, lesson_id: str, *, reviewer: str) -> list[dict[str, Any]]:
        """Failed repairs of the same failure, each with its explicit status. For reviewers only."""
        self.policy.check("reviewers", reviewer)
        row = self._lesson(lesson_id)[0]
        rows = self.db.execute(
            "SELECT digest, fixing_revision, note FROM negatives WHERE failure_key = ? ORDER BY digest",
            (row["failure_key"],),
        )
        return [{"status": "unsuccessful_repair", **dict(item)} for item in rows]

    # Independent checks

    def _checker(self, lesson: Lesson, repair: Repair, verifier: str, run: Replay) -> None:
        """Whoever checks took no part in the repair or the lesson, and neither did whoever ran the test."""
        self.policy.check("verifiers", verifier)
        involved = {*repair.people, lesson.author.casefold()}
        require(verifier.casefold() not in involved, "verifier_not_independent")
        require(run.executor.casefold() not in involved, "executor_not_independent")

    def record_rerun(self, lesson_id: str, receipt: Any, *, verifier: str) -> Literal["confirmed", "refuted"]:
        """An independent run of the regression test at the fixing revision. A failure withdraws the lesson."""
        run = read_replay(receipt)
        with self.transaction():
            row, lesson, repair = self._lesson(lesson_id)
            self._checker(lesson, repair, verifier, run)
            require(run.revision == lesson.fixing_revision, "replay_revision_wrong")
            # The environment may differ. A rerun elsewhere is the stronger check.
            require(run.comparable[:2] == repair.before.comparable[:2], "replay_not_comparable")
            require(run.state != "incomplete", "replay_incomplete")
            return self._record(row, "rerun", verifier, receipt, "confirmed" if run.state == "passed" else "refuted")

    def probe_cause(
        self, lesson_id: str, receipt: Any, *, verifier: str, patch_digest: str
    ) -> Literal["confirmed", "refuted"]:
        """A run with the repair in place and only the stated cause put back, by the patch with this digest.

        If the test still passes, something else was wrong, and the lesson is withdrawn.
        """
        run = read_replay(receipt)
        require(re.fullmatch(r"[0-9a-f]{64}", patch_digest), "patch_digest_invalid")
        with self.transaction():
            row, lesson, repair = self._lesson(lesson_id)
            self._checker(lesson, repair, verifier, run)
            known = (lesson.failing_revision, lesson.fixing_revision)
            require(run.revision not in known, "probe_is_not_a_probe")
            require(run.comparable == repair.before.comparable, "replay_not_comparable")
            require(run.state != "incomplete", "replay_incomplete")
            outcome: Literal["confirmed", "refuted"] = "confirmed" if run.state == "failed" else "refuted"
            return self._record(row, "probe", verifier, receipt, outcome, patch_digest)

    def _record(
        self,
        row: Any,
        kind: Literal["rerun", "probe"],
        verifier: str,
        receipt: Any,
        outcome: Literal["confirmed", "refuted"],
        patch_digest: str | None = None,
    ) -> Literal["confirmed", "refuted"]:
        require(row["state"] in ("candidate", "admitted"), "lesson_not_open")
        lesson_id = row["lesson_id"]
        identity = digest([lesson_id, kind, receipt["receipt_sha256"], verifier, patch_digest])
        self.db.execute(
            "INSERT OR IGNORE INTO checks VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                identity,
                lesson_id,
                kind,
                verifier,
                outcome,
                canonical_bytes(receipt).decode(),
                patch_digest,
                self.now,
            ),
        )
        self._audit(verifier, f"{kind}_{outcome}", lesson_id, {"check": identity})
        if outcome == "refuted":
            self._close(row, verifier, "replay_failed" if kind == "rerun" else "cause_refuted")
        return outcome

    def _verification(self, lesson_id: str) -> tuple[list[str], str]:
        """What is still missing, and the digest of the checks that a review rests on."""
        rows = self.db.execute("SELECT * FROM checks WHERE lesson_id = ? ORDER BY digest", (lesson_id,)).fetchall()
        good = [r for r in rows if r["outcome"] == "confirmed" and r["verifier"] in self.policy.verifiers]
        kinds = {r["kind"] for r in good}
        missing = [
            code for kind, code in (("rerun", "rerun_missing"), ("probe", "cause_unverified")) if kind not in kinds
        ]
        return missing, digest([r["digest"] for r in good])

    # Review

    def similar(self, lesson_id: str) -> dict[str, tuple[str, ...]]:
        """Other lessons with the same change or nearly the same reasoning, with their state. Refused ones count too.

        Each looks new by its receipt. Together they would count one finding twice, or bring a refused one back.
        """
        mine = self._lesson(lesson_id)[1]
        changes, text = _changes(mine), fingerprint(_reasoning(mine))[1]
        found = {}
        for row in self.db.execute("SELECT lesson_id, state, body FROM lessons ORDER BY lesson_id").fetchall():
            other = Lesson.model_validate_json(row["body"])
            why = {
                "same_change": bool(changes & _changes(other)),
                "same_reasoning": near(text, fingerprint(_reasoning(other))[1]),
            }
            if row["lesson_id"] != lesson_id and any(why.values()):
                found[row["lesson_id"]] = (row["state"], *(name for name, hit in why.items() if hit))
        return found

    def similar_digest(self, lesson_id: str) -> str | None:
        found = self.similar(lesson_id)
        return digest([[name, *why] for name, why in found.items()]) if found else None

    def decide(
        self,
        lesson_id: str,
        *,
        reviewer: str,
        decision: Literal["admit", "reject"],
        reason: str,
        similar_digest: str | None = None,
    ) -> AdmissionDecision:
        """Whoever admits a lesson that resembles others names exactly the set that they looked at."""
        self.policy.check("reviewers", reviewer)
        with self.transaction():
            row, lesson, repair = self._lesson(lesson_id)
            require(row["state"] in ("candidate", "admitted"), "lesson_not_open")
            require(reviewer.casefold() not in {*repair.people, lesson.author.casefold()}, "reviewer_not_independent")
            missing, verification = self._verification(lesson_id)
            if decision == "admit":
                runs = [run.executor for run in (repair.before, repair.after) if run]
                own = any(same(repair.author, name) for name in (*runs, repair.reviewer))
                # The product compares names exactly, so `Fixer` could have checked `fixer`.
                reproduced = repair.state == "independently_reproduced_correction" and not own
                require(reproduced, "repair_not_reproduced")
                problems = missing + self._content_problems(row, lesson, repair, "rag")
                if problems:
                    raise Refused(problems[0])
                require(self.similar_digest(lesson_id) == similar_digest, "similar_lessons_not_acknowledged")
                self._research.register_derivative(
                    lesson_id, kind="lesson", use="rag", parents=_parents(lesson), actor=reviewer
                )
            record = AdmissionDecision(
                subject_id=lesson_id,
                subject_digest=row["digest"],
                policy_digest=self.policy.digest(),
                rights_digest=self._rights_digest(lesson),
                verification_digest=verification,
                reviewer=reviewer,
                decision=decision,
                reason=reason,
                decided_at=self.now,
            )
            if decision == "reject":
                self._stop(lesson_id, reviewer, "lesson-rejected")
            state = "admitted" if decision == "admit" else "rejected"
            self.db.execute(
                "UPDATE lessons SET state = ?, decision = ? WHERE lesson_id = ?",
                (state, record.canonical().decode(), lesson_id),
            )
            self._audit(reviewer, f"lesson_{state}", lesson_id, {"decision": record.digest()})
        return record

    def _rights_digest(self, lesson: Lesson) -> str:
        return self._research.rights_digest((s.source_id, s.revision) for s in lesson.sources)

    # Use

    def problems(self, lesson_id: str, use: str = "rag") -> list[str]:
        """Every reason why the lesson may not be used now, for any code."""
        own = self._own_problems(lesson_id, use)
        if self._lesson(lesson_id)[0]["state"] != "admitted":
            return own
        return list(dict.fromkeys(own + self._research.node_problems(f"lesson:{lesson_id}", use)))

    def _own_problems(self, lesson_id: str, use: str) -> list[str]:
        """What this library knows. The research store asks for it whenever something built on the lesson is checked."""
        row, lesson, repair = self._lesson(lesson_id)
        if row["state"] != "admitted":
            return [f"lesson_{row['state']}"]
        decision = AdmissionDecision.model_validate_json(row["decision"])
        missing, _ = self._verification(lesson_id)
        reviewed = (decision.subject_digest, decision.policy_digest, decision.rights_digest)
        current = (row["digest"], self.policy.digest(), self._rights_digest(lesson))
        stale = ["review_stale"] if reviewed != current else []
        return list(dict.fromkeys(missing + stale + self._content_problems(row, lesson, repair, use)))

    def _revision(self) -> str:
        return digest([self.audit_head(), self._guard.digest if self._guard else None])

    def _changes(self) -> set[str]:
        rows = self.db.execute(
            "SELECT body ->> 'valid_from', body ->> 'expires_at' FROM lessons WHERE state = 'admitted'"
        )
        return {at for row in rows for at in row}

    def _content_problems(self, row: Any, lesson: Lesson, repair: Repair, use: str) -> list[str]:
        now, problems = self.now, []
        if lesson.valid_from > now:
            problems.append("lesson_not_yet_valid")
        if lesson.expires_at <= now:
            problems.append("lesson_expired")
        guard = self._guard
        if guard is None:
            problems.append("holdout_guard_unavailable")
        elif (
            guard.knows_family(lesson.family)
            or any(guard.knows_digest(item) for item in self._evidence(lesson, repair))
            or any(guard.overlaps(text) for text in _texts(lesson))
        ):
            problems.append("holdout_content")  # Protected after the lesson was admitted.
        revoked = {item["digest"] for item in self.db.execute("SELECT digest FROM revoked_evidence")}
        if not revoked.isdisjoint(self._evidence(lesson, repair)):
            problems.append("evidence_revoked")
        # A rival counts once its own cause passed a probe. An unchecked claim cannot take down a checked one.
        rivals = (
            "SELECT 1 FROM lessons l WHERE failure_key = ? AND cause != ? AND state IN ('candidate', 'admitted') AND"
            " EXISTS (SELECT 1 FROM checks c WHERE c.lesson_id = l.lesson_id AND kind = 'probe'"
            " AND outcome = 'confirmed')"
        )
        if self.row(rivals, row["failure_key"], row["cause"]):
            problems.append("cause_disputed")
        failed = "SELECT 1 FROM negatives WHERE failure_key = ? AND fixing_revision = ?"
        if self.row(failed, row["failure_key"], row["fixing_revision"]):
            problems.append("fix_contested")
        for source in lesson.sources:
            problems += self._research.source_problems(source.source_id, source.revision, use)
        return problems

    def _evidence(self, lesson: Lesson, repair: Repair) -> set[str]:
        """Every digest that the lesson rests on, including the independent checks and the failed approaches."""
        found = {repair.digest, *repair.components, *(item.evidence_digest for item in lesson.failed_approaches)}
        for row in self.db.execute("SELECT * FROM checks WHERE lesson_id = ?", (lesson.lesson_id,)):
            run = read_replay(json.loads(row["receipt"]))
            found |= {run.digest, run.evidence_sha256, *run.comparable[1:]}
            found |= {row["patch_digest"]} if row["patch_digest"] else set()
        return found

    @staticmethod
    def _applies(
        affected: Iterable[Mapping[str, str]], dependencies: Iterable[Mapping[str, str]], code: CodeState
    ) -> tuple[str | None, Literal["defect_present", "already_repaired"]]:
        """Compare content, not commit order. A changed symbol or version means the lesson says nothing about it."""
        states = set()
        for item in affected:
            found = code.symbols.get((item["path"], item["symbol"]))
            if found is None:
                return "symbol_absent", "defect_present"
            if item["defective_sha256"] == item["repaired_sha256"] == found:
                continue  # Needed as context, and unchanged by the repair.
            if found not in (item["defective_sha256"], item["repaired_sha256"]):
                return "symbol_changed", "defect_present"
            states.add(found == item["repaired_sha256"])
        if any(code.dependencies.get(d["name"]) != d["version"] for d in dependencies):
            return "dependency_changed", "defect_present"
        if len(states) != 1:
            return "partly_repaired", "defect_present"
        return None, "already_repaired" if states == {True} else "defect_present"

    def retrieve(self, code: CodeState, *, symptom: str = "", limit: int = 5) -> Retrieval:
        """Lessons that apply to exactly this code. The rest are only counted, by their first reason.

        The code comes first, because it is quick to compare and most lessons are about something else. Whatever
        applies is then checked in full, and nothing else is returned.
        """
        require(1 <= limit <= 20, "limit_invalid")
        withheld: Counter[str] = Counter()
        found: list[tuple[int, Match]] = []
        asked = _words(symptom)
        rows = self.db.execute(
            "SELECT lesson_id, body -> '$.affected' AS affected, body -> '$.dependencies' AS dependencies FROM lessons"
            " ORDER BY lesson_id"
        )
        for row in rows.fetchall():
            lesson_id = row["lesson_id"]
            reason, relation = self._applies(json.loads(row["affected"]), json.loads(row["dependencies"]), code)
            problems = [reason] if reason else self.problems(lesson_id)
            if problems:
                withheld[problems[0]] += 1
                continue
            stored, lesson, _ = self._lesson(lesson_id)
            shared = sorted(asked & _words(f"{lesson.symptom} {lesson.conditions}"))
            why = [f"same content: {item.path} {item.symbol}" for item in lesson.affected]
            why += [f"same version: {item.name} {item.version}" for item in lesson.dependencies]
            why += [f"symptom words: {', '.join(shared[:10])}"] if shared else []
            match = Match(
                lesson=lesson,
                relation=relation,
                why_similar=tuple(why),
                counterexample=lesson.counterexample,
                node=f"lesson:{lesson_id}",
                decision=AdmissionDecision.model_validate_json(stored["decision"]),
            )
            found.append((-len(shared), match))
        found.sort(key=lambda item: (item[1].relation != "defect_present", item[0], item[1].lesson.lesson_id))
        if len(found) > limit:
            withheld["over_limit"] = len(found) - limit
        return Retrieval(tuple(match for _, match in found[:limit]), dict(sorted(withheld.items())))

    def at(self, code: CodeState) -> LessonView:
        """The lessons for one state of the code, behind the shared `KnowledgeStore` port."""
        return LessonView(self, code)

    # Withdrawal

    def withdraw(self, lesson_id: str, *, actor: str, reason: str) -> None:
        """Anyone with a role may stop a lesson. It cannot come back; a corrected one is a new lesson."""
        require(any(actor in self.policy.members(role) for role in ROLES), "role_not_authorized")
        identifier(reason, "reason_invalid")
        with self.transaction():
            row = self._lesson(lesson_id)[0]
            require(row["state"] in ("candidate", "admitted"), "lesson_not_open")
            self._close(row, actor, reason)

    def revoke_evidence(self, evidence_digest: str, *, actor: str, reason: str) -> None:
        """Stop every lesson that rests on one receipt, fixture, environment, merge record or cause record."""
        require(actor in self.policy.reviewers | self.policy.rights_officers, "role_not_authorized")
        identifier(reason, "reason_invalid")
        digest_of(evidence_digest)
        with self.transaction():
            self.db.execute(
                "INSERT OR IGNORE INTO revoked_evidence VALUES (?, ?, ?)", (evidence_digest, reason, self.now)
            )
            self._audit(actor, "evidence_revoked", evidence_digest, {"reason": reason})
            for row in self.db.execute("SELECT * FROM lessons WHERE state IN ('candidate', 'admitted')").fetchall():
                _, lesson, repair = self._lesson(row["lesson_id"])
                if evidence_digest in self._evidence(lesson, repair):
                    self._close(row, actor, "evidence_revoked")

    def _close(self, row: Any, actor: str, reason: str) -> None:
        self._stop(row["lesson_id"], actor, reason)
        self.db.execute("UPDATE lessons SET state = 'withdrawn' WHERE lesson_id = ?", (row["lesson_id"],))
        self._audit(actor, "lesson_withdrawn", row["lesson_id"], {"reason": reason, "digest": row["digest"]})

    def _stop(self, lesson_id: str, actor: str, reason: str) -> None:
        """Revoke what was built on the lesson. This is another database, so it goes first.

        An interrupted admission can leave a node for a lesson that is still a candidate, so the state does not matter.
        """
        node = f"lesson:{lesson_id}"
        if self._research.node_problems(node)[:1] not in (["derivative_unknown"], ["derivative_revoked"]):
            self._research.revoke(node, actor=actor, reason=reason)

    @property
    def research(self) -> ResearchStore:
        return self._research

    def lesson(self, lesson_id: str) -> Lesson:
        """An admitted lesson that may be used now."""
        problems = self.problems(lesson_id)
        if problems:
            raise Refused("lesson_unusable", because=problems[0])
        return self._lesson(lesson_id)[1]

    # What may be learned

    def statements(self, node: str) -> tuple[str, ...]:
        """The words that a lesson stands for, for `adaptation.data.admit`. A lesson that may not be used states none.

        A failed approach is left out: it was shown not to work.
        """
        lesson_id = node.removeprefix("lesson:")
        if node == lesson_id or self.row("SELECT 1 FROM lessons WHERE lesson_id = ?", lesson_id) is None:
            return ()
        if self.problems(lesson_id, "training"):
            return ()
        lesson = self._lesson(lesson_id)[1]
        parts = (lesson.symptom, lesson.conditions, lesson.cause.explanation, lesson.repair, lesson.counterexample)
        return (*parts, "\n".join(parts))

    def refused_texts(self) -> tuple[str, ...]:
        """All reasoning that nobody has verified or that was refused. None of it may be learned under any name."""
        found = []
        for row in self.db.execute("SELECT lesson_id, body FROM lessons ORDER BY lesson_id").fetchall():
            lesson = Lesson.model_validate_json(row["body"])
            if self.problems(row["lesson_id"]):
                found += [lesson.cause.explanation, lesson.repair]
            found += [item.approach for item in lesson.failed_approaches]
        found += [row["note"] for row in self.db.execute("SELECT note FROM negatives ORDER BY digest")]
        return tuple(dict.fromkeys(found))

    # Regression links

    def record_regression(self, lesson_id: str, receipt: Any, *, verifier: str) -> Literal["passed", "failed"]:
        """A later run of the regression test on another revision. A failure says that the defect is back.

        It does not refute the lesson, which is about its own two revisions.
        """
        self.policy.check("verifiers", verifier)
        run = read_replay(receipt)
        with self.transaction():
            row, lesson, repair = self._lesson(lesson_id)
            require(row["state"] == "admitted", "lesson_not_admitted")
            self._checker(lesson, repair, verifier, run)
            require(run.revision not in (lesson.failing_revision, lesson.fixing_revision), "regression_not_later")
            require(run.comparable[:2] == repair.before.comparable[:2], "replay_not_comparable")
            require(run.state != "incomplete", "replay_incomplete")
            outcome: Literal["passed", "failed"] = "passed" if run.state == "passed" else "failed"
            values = (digest([lesson_id, run.digest]), lesson_id, run.revision, outcome, verifier, self.now)
            if self.db.execute("INSERT OR IGNORE INTO regressions VALUES (?, ?, ?, ?, ?, ?)", values).rowcount:
                self._audit(verifier, f"regression_{outcome}", lesson_id, {"run": run.digest, "revision": run.revision})
        return outcome

    def regressions(self) -> dict[str, dict[str, Any]]:
        """For each admitted lesson, its test and what later runs said. No run is `not_run`, and never a pass."""
        found = {}
        for row in self.db.execute("SELECT lesson_id FROM lessons WHERE state = 'admitted' ORDER BY lesson_id"):
            lesson = self._lesson(row["lesson_id"])[1]
            runs = self.db.execute(
                "SELECT revision, outcome FROM regressions WHERE lesson_id = ? ORDER BY at, rowid", (row["lesson_id"],)
            ).fetchall()
            latest: dict[str, set[str]] = {}
            for run in runs:
                latest.setdefault(run["revision"], set()).add(run["outcome"])
            last = latest[runs[-1]["revision"]] if runs else set()
            state = "not_run" if not runs else "unstable" if len(last) > 1 else next(iter(last))
            found[row["lesson_id"]] = {
                "test": lesson.regression_test,
                "issue": f"{lesson.issue.repo}#{lesson.issue.number}",
                "revisions": len(latest),
                "failed_revisions": sum("failed" in outcomes for outcomes in latest.values()),
                "state": state,
            }
        return found

    # Documentation proposals

    def propose_note(self, note_id: str, lesson_ids: list[str], *, actor: str) -> str:
        """Draft a cited note when the same cause has recurred in different incidents. It is only a proposal."""
        self.policy.check("producers", actor)
        lessons = [self._lesson(item)[1] for item in sorted(set(lesson_ids))]
        for lesson in lessons:
            problems = self.problems(lesson.lesson_id)
            if problems:
                raise Refused("lesson_unusable", because=problems[0])
        require(len({lesson.family for lesson in lessons}) > 1, "misunderstanding_not_recurring")
        require(len({lesson.cause.category for lesson in lessons}) == 1, "causes_differ")
        lines = [f"# Proposal: recurring {lessons[0].cause.category.replace('_', ' ')} failures", ""]
        lines += ["Generated from verified lessons. Not reviewed as documentation.", ""]
        for lesson in lessons:
            lines += [f"- **{lesson.symptom}** {lesson.cause.explanation}"]
            lines += [f"  Not when: {lesson.counterexample}"]
            lines += [f"  Evidence: lesson {lesson.lesson_id}, receipt {lesson.receipt_digest}"]
        with self.transaction():
            require(self.row("SELECT 1 FROM notes WHERE note_id = ?", note_id) is None, "note_exists")
            node = self._research.register_derivative(
                note_id,
                kind="document",
                use="rag",
                parents=[f"lesson:{lesson.lesson_id}" for lesson in lessons],
                actor=actor,
            )
            listed = json.dumps([lesson.lesson_id for lesson in lessons])
            self.db.execute(
                "INSERT INTO notes VALUES (?, ?, ?, ?, ?)", (note_id, node, "\n".join(lines) + "\n", listed, self.now)
            )
            self._audit(actor, "note_proposed", note_id)
        return node

    def note(self, note_id: str) -> dict[str, Any]:
        """A draft and its state. A stale note keeps no text, because its lessons may not be shown any more."""
        row = self.row("SELECT * FROM notes WHERE note_id = ?", note_id)
        require(row, "note_unknown")
        reasons = self._research.node_problems(row["node"])
        for lesson_id in json.loads(row["lessons"]):
            reasons += self.problems(lesson_id)
        if reasons:
            return {"state": "stale", "text": None, "reasons": list(dict.fromkeys(reasons))}
        return {"state": "proposal", "text": row["body"], "reasons": []}

    def _lesson(self, lesson_id: str) -> tuple[Any, Lesson, Repair]:
        row = self.row("SELECT * FROM lessons WHERE lesson_id = ?", lesson_id)
        if row is None:
            raise Refused("lesson_unknown")
        return row, Lesson.model_validate_json(row["body"]), read_repair(json.loads(row["receipt"]))


class LessonView:
    """Implements `gefi_model.ports.KnowledgeStore` for one exact state of the code."""

    def __init__(self, library: ExperienceLibrary, code: CodeState) -> None:
        self._library, self._code = library, code

    @property
    def integration(self) -> Integration:
        found = self._library.retrieve(self._code, limit=20).matches
        real = bool(found) and all(m.lesson.integration is Integration.INTEGRATED for m in found)
        return Integration.INTEGRATED if real else Integration.MOCK

    def search(self, query: str, limit: int) -> tuple[RetrievedSource, ...]:
        out = []
        for match in self._library.retrieve(self._code, symptom=query, limit=limit).matches:
            lesson, content = match.lesson, match.lesson.canonical()
            real = lesson.integration is Integration.INTEGRATED
            reference = EvidenceReference(
                reference_id=lesson.lesson_id,
                title=lesson.symptom[:500],
                locator=ReceiptLocator(contract=lesson.CONTRACT, digest=lesson.digest()),
                content_sha256=sha256_hex(content),
                data_class=DataClass.INTERNAL if real else DataClass.SYNTHETIC,
                evidence_class=EvidenceClass.REPRODUCED if real else EvidenceClass.DEMO,
                retrieved_at=self._library.now,
            )
            out.append(RetrievedSource(reference, content))
        return tuple(out)


def _parents(lesson: Lesson) -> list[str]:
    return [f"source:{item.source_id}@{item.revision}" for item in lesson.sources]


def _texts(lesson: Lesson) -> list[str]:
    """Each free text on its own, because a match must not be diluted by the text around it."""
    failed = [item.approach for item in lesson.failed_approaches]
    return [lesson.symptom, lesson.conditions, lesson.cause.explanation, lesson.counterexample, lesson.repair, *failed]


def _reasoning(lesson: Lesson) -> str:
    return f"{lesson.cause.explanation}\n{lesson.repair}"


def _changes(lesson: Lesson) -> set[tuple[str, str, str, str]]:
    changed = [a for a in lesson.affected if a.defective_sha256 != a.repaired_sha256]
    return {(a.path, a.symbol, a.defective_sha256, a.repaired_sha256) for a in changed}


def _substance(lesson: Lesson) -> str:
    """What a lesson says, without who says it, when, and under which name."""
    named = {"lesson_id", "author", "origin", "family", "issue", "known_at", "valid_from", "expires_at", "integration"}
    return digest(lesson.model_dump(mode="json", exclude=named))
