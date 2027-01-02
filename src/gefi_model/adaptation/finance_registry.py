"""Append-only finance trial records with a fresh rights and portfolio decision at each review."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Annotated, BinaryIO, Literal, Self

from pydantic import Field, model_validator

from gefi_model.adaptation.finance_data import Audit, FinanceDataset, ReadInput, Slice, Task, inspect_dataset
from gefi_model.adaptation.improvement import TRAINING_ENABLED
from gefi_model.adaptation.portfolio import Candidate, Domain, Effort, Limits, PortfolioDecision, decide_portfolio
from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts.common import (
    Code,
    Count,
    Digest,
    Identifier,
    Integration,
    Model,
    Positive,
    Timestamp,
    inconsistent,
)
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.knowledge.policy import require, same
from gefi_model.knowledge.rights import Subject
from gefi_model.knowledge.storage import Clock, Store, immutable, utc_now

SCHEMA = """
CREATE TABLE finance_plans (
    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, purpose TEXT NOT NULL, dataset TEXT NOT NULL, body TEXT NOT NULL
) STRICT;
CREATE TABLE finance_subjects (
    id TEXT PRIMARY KEY, plan TEXT NOT NULL REFERENCES finance_plans, kind TEXT NOT NULL, subject TEXT NOT NULL,
    CHECK (id = plan || ':' || kind || ':' || subject)
) STRICT;
CREATE INDEX finance_subscribers ON finance_subjects(kind, subject, plan);
CREATE TABLE finance_attempts (
    id TEXT PRIMARY KEY, plan TEXT NOT NULL REFERENCES finance_plans, configuration TEXT NOT NULL, body TEXT NOT NULL,
    CHECK (id = plan || ':' || configuration)
) STRICT;
CREATE TABLE finance_admissions (
    id TEXT PRIMARY KEY, plan TEXT NOT NULL REFERENCES finance_plans, configuration TEXT NOT NULL, body TEXT NOT NULL,
    CHECK (id = plan || ':' || configuration)
) STRICT;
""" + "".join(
    immutable(name, "finance_record_immutable", *keys)
    for name, keys in (
        ("finance_plans", ("id",)),
        ("finance_subjects", ("id",)),
        ("finance_attempts", ("id",)),
        ("finance_admissions", ("id",)),
    )
)


class Configuration(Model):
    role: Literal["deterministic", "small_ml", "retrieval"]
    settings: Digest
    manifest: Digest
    environment: Digest
    seed: Count


class Budget(Model):
    attempts: Positive
    wall_ms: Positive
    peak_memory_mb: Positive
    machine_microusd: Count


class Plan(Model):
    contract: Literal["gefi.model.finance-trial.v1"] = "gefi.model.finance-trial.v1"
    dataset: Digest
    task: Task
    author: Identifier
    registered_at: Timestamp
    configurations: Annotated[dict[Identifier, Configuration], Field(min_length=2, max_length=128)]
    budget: Budget
    independent_plan: Digest
    fallback_manifest: Digest
    portfolio_limits: Digest | None = None

    @model_validator(mode="after")
    def _arms(self) -> Self:
        roles = {row.role for row in self.configurations.values()}
        contender = "retrieval" if self.task == "retrieval_explanation" else "small_ml"
        if roles != {"deterministic", contender} or len(self.configurations) > self.budget.attempts:
            raise inconsistent("a task needs a deterministic control and a separate, budgeted candidate")
        if len({digest(row.to_wire()) for row in self.configurations.values()}) != len(self.configurations):
            raise inconsistent("distinct configuration names must bind distinct configurations")
        if any(
            c.role == "deterministic" and c.manifest != self.fallback_manifest for c in self.configurations.values()
        ):
            raise inconsistent("the rollback manifest must be the frozen deterministic control")
        return self

    def identity(self) -> Digest:
        wire = self.to_wire()
        if self.portfolio_limits is None:
            wire.pop("portfolio_limits")
        return digest(wire)


def methodology_digest(dataset: FinanceDataset, plan: Plan) -> Digest:
    """Version the target, named feature recipes, evaluation protocol and portfolio thresholds together."""
    return digest([
        "gefi.model.finance-methodology.v1", dataset.task, dataset.target_contract,
        {name: feature.recipe for name, feature in dataset.features.items()},
        plan.independent_plan, plan.portfolio_limits,
    ])  # fmt: skip


ReadMethodology = Callable[[Access, Digest], Digest | None]
"""Resolve the currently approved methodology for the registered trial's research line, under caller scope."""


class SliceResult(Model):
    slice: Slice
    examples: Positive
    failures: Count
    loss_millionths: Count | None

    @model_validator(mode="after")
    def _counts(self) -> Self:
        if self.failures > self.examples:
            raise inconsistent("slice failures cannot exceed observations")
        return self


class Attempt(Model):
    configuration: Identifier
    started_at: Timestamp
    ended_at: Timestamp
    state: Literal["completed", "failed", "interrupted"]
    artifact: Digest | None
    artifact_bytes: Count
    effort: Effort
    slices: Annotated[tuple[SliceResult, ...], Field(max_length=128)] = ()

    @model_validator(mode="after")
    def _logged(self) -> Self:
        slices = {digest(row.slice.to_wire()) for row in self.slices}
        if (
            self.started_at > self.ended_at
            or self.effort.attempts != 1
            or (self.state == "completed") != (self.artifact is not None)
            or (self.artifact is not None) != bool(self.artifact_bytes)
            or len(slices) != len(self.slices)
        ):
            raise inconsistent("an attempt records one outcome, artifact size and unique slice observations")
        return self


class Review(Model):
    """Authenticated by the host. A trial may never mint its own independent review."""

    dataset: Digest
    plan: Digest
    custody: Digest
    control_artifact: Digest
    candidate_artifact: Digest
    baseline: Digest
    candidate: Digest
    attempts: Digest
    reviewer: Identifier
    evaluated_at: Timestamp
    expires_at: Timestamp


ReadReview = Callable[[Digest], Review | None]
ReadArtifact = Callable[[Access, Digest, Digest], AbstractContextManager[BinaryIO] | None]
"""Open an immutable, scoped artifact snapshot by trial and digest. The host supplies the bytes."""

MAX_REVIEW_ARTIFACT_BYTES = 64 * 1024 * 1024
ARTIFACT_CHUNK_BYTES = 1024 * 1024


class FinanceRollback(Model):
    contract: Literal["gefi.model.finance-rollback.v1"] = "gefi.model.finance-rollback.v1"
    plan: Digest
    dataset: Digest
    keep: Digest
    retire: Digest
    approach: Literal["deterministic_lookup"] = "deterministic_lookup"


class Decision(Model):
    outcome: Literal["no_go", "candidate_for_review"]
    reasons: tuple[Code, ...]
    data: Audit
    portfolio: PortfolioDecision
    rollback: FinanceRollback
    effective: Literal[False] = False


class FinanceRegistry(Store):
    system = "finance-trials"
    migrations = (SCHEMA,)
    recorded = ("finance_plans", "finance_subjects", "finance_attempts", "finance_admissions")

    def __init__(self, path: str | Path, *, clock: Clock = utc_now) -> None:
        super().__init__(path, clock=clock)
        try:
            self.verify_audit()
        except BaseException:
            self.close()
            raise

    def register(self, access: Access, dataset: FinanceDataset, plan: Plan) -> Digest:
        """Register metadata only, before any attempt. Registration grants no right to fit."""
        require(dataset.tenant == access.tenant and dataset.purpose in access.purposes, "dataset_scope_denied")
        require(plan.dataset == dataset.identity() and plan.task == dataset.task, "finance_dataset_mismatch")
        require(same(plan.author, access.principal), "finance_registration_not_by_author")
        require(
            dataset.registered_at <= plan.registered_at <= self.now < dataset.valid_until,
            "finance_plan_outside_validity",
        )
        name = plan.identity()
        with self.transaction():
            require(self.row("SELECT 1 FROM finance_plans WHERE id = ?", name) is None, "finance_plan_repeated")
            row = (
                name,
                dataset.tenant,
                dataset.purpose,
                canonical_bytes(dataset.canonical_fields()).decode(),
                plan.model_dump_json(),
            )
            self._append(
                "finance_plans", row, actor=access.principal, action="finance_plan_frozen", subject=name, detail={}
            )
            subjects = {source.subject for source in dataset.inputs.values()}
            if dataset.export_requested:
                subjects.update(source.export_subject for source in dataset.inputs.values() if source.export_subject)
            for kind, subject in sorted((s.kind, s.identity) for s in subjects):
                self._append(
                    "finance_subjects",
                    (f"{name}:{kind}:{subject}", name, kind, subject),
                    actor=access.principal,
                    action="finance_input_bound",
                    subject=name,
                    detail={},
                )
        return name

    def _plan(self, access: Access, name: Digest) -> tuple[FinanceDataset, Plan]:
        row = self.row("SELECT * FROM finance_plans WHERE id = ? AND tenant = ?", name, access.tenant)
        require(row is not None and row["purpose"] in access.purposes, "finance_plan_unavailable")
        dataset, plan = FinanceDataset.model_validate_json(row["dataset"]), Plan.model_validate_json(row["body"])
        require(plan.identity() == name and plan.dataset == dataset.identity(), "finance_plan_altered")
        return dataset, plan

    def record(self, access: Access, name: Digest, attempt: Attempt) -> None:
        """Record every completed or failed attempt. Overruns stay in the book and hold the candidate."""
        with self.transaction():
            _, plan = self._plan(access, name)
            require(same(access.principal, plan.author), "finance_attempt_not_by_author")
            require(attempt.configuration in plan.configurations, "finance_attempt_not_registered")
            require(
                plan.registered_at <= attempt.started_at <= attempt.ended_at <= self.now, "finance_attempt_unordered"
            )
            require(
                self.row(
                    "SELECT 1 FROM finance_attempts WHERE plan = ? AND configuration = ?", name, attempt.configuration
                )
                is None,
                "finance_attempt_repeated",
            )
            row = (f"{name}:{attempt.configuration}", name, attempt.configuration, attempt.model_dump_json())
            self._append(
                "finance_attempts",
                row,
                actor=access.principal,
                action="finance_attempt_logged",
                subject=name,
                detail={},
            )

    def preflight(self, access: Access, name: Digest, read: ReadInput, guard: HoldoutGuard | None) -> Audit:
        dataset, _ = self._plan(access, name)
        return inspect_dataset(dataset, access, self.now, read, guard)

    def note_preflight(
        self, access: Access, name: Digest, configuration: str, read: ReadInput, guard: HoldoutGuard | None
    ) -> Audit:
        """Record the rights snapshot before the attempt. This record never launches training."""
        with self.transaction():
            dataset, plan = self._plan(access, name)
            require(same(access.principal, plan.author), "finance_attempt_not_by_author")
            require(configuration in plan.configurations, "finance_attempt_not_registered")
            key = f"{name}:{configuration}"
            require(
                self.row("SELECT 1 FROM finance_admissions WHERE id = ?", key) is None, "finance_preflight_repeated"
            )
            audit = inspect_dataset(dataset, access, self.now, read, guard)
            if (
                dataset.task == "numeric_prediction"
                and audit.integration is Integration.INTEGRATED
                and not TRAINING_ENABLED
            ):
                audit = audit.model_copy(update={"reasons": tuple(sorted({*audit.reasons, "training_disabled"}))})
            row = (key, name, configuration, audit.model_dump_json())
            self._append(
                "finance_admissions",
                row,
                actor=access.principal,
                action="finance_preflight_recorded",
                subject=name,
                detail={},
            )
        return audit

    def history(
        self,
        access: Access,
        name: Digest,
        read: ReadInput,
        guard: HoldoutGuard | None,
        *,
        read_methodology: ReadMethodology | None = None,
    ) -> tuple[Attempt, ...]:
        """Release recorded measurements only while their dataset rights still hold."""
        dataset, plan = self._plan(access, name)
        method = methodology_digest(dataset, plan)
        audit = inspect_dataset(dataset, access, self.now, read, guard)
        require(audit.allowed and audit.checked_at <= self.now < audit.valid_until, "finance_history_not_current")
        attempts, admissions = self._attempts(name)
        method_problem = _methodology_problem(read_methodology, access, name, method)
        final = inspect_dataset(dataset, access, self.now, read, guard)
        require(
            final.allowed
            and audit.checked_at <= final.checked_at <= self.now < final.valid_until
            and _same_authority(audit, final)
            and not _admission_problems(attempts, admissions, final)
            and (method_problem is None or (read_methodology is None and final.integration is Integration.MOCK)),
            "finance_history_not_current",
        )
        return attempts

    def _attempts(self, name: Digest) -> tuple[tuple[Attempt, ...], dict[str, Audit]]:
        rows = self.db.execute(
            "SELECT a.configuration, a.body, p.body AS admission FROM finance_attempts a "
            "LEFT JOIN finance_admissions p USING (id) WHERE a.plan = ? ORDER BY a.configuration",
            (name,),
        ).fetchall()
        return (
            tuple(Attempt.model_validate_json(row["body"]) for row in rows),
            {row["configuration"]: Audit.model_validate_json(row["admission"]) for row in rows if row["admission"]},
        )

    def affected(self, access: Access, subject: Subject) -> tuple[Digest, ...]:
        rows = self.db.execute(
            "SELECT p.id, p.purpose FROM finance_subjects s JOIN finance_plans p ON p.id = s.plan "
            "WHERE s.kind = ? AND s.subject = ? AND p.tenant = ? ORDER BY p.id",
            (subject.kind, subject.identity, access.tenant),
        )
        return tuple(row["id"] for row in rows if row["purpose"] in access.purposes)

    def decide(
        self,
        access: Access,
        name: Digest,
        *,
        read: ReadInput,
        guard: HoldoutGuard | None,
        baseline: Candidate,
        candidate: Candidate,
        limits: Limits,
        read_review: ReadReview | None = None,
        read_artifact: ReadArtifact | None = None,
        read_methodology: ReadMethodology | None = None,
    ) -> Decision:
        """Recheck data before reporting the result of the established portfolio gate."""
        dataset, plan = self._plan(access, name)
        now = self.now
        method = methodology_digest(dataset, plan)
        audit = inspect_dataset(dataset, access, now, read, guard)
        attempts, admissions = self._attempts(name)
        reasons = (
            set(audit.reasons) | _attempt_problems(plan, attempts) | _admission_problems(attempts, admissions, audit)
        )
        if problem := _methodology_problem(read_methodology, access, name, method):
            reasons.add(problem)
        if plan.portfolio_limits != digest(limits.to_wire()):
            reasons.add("portfolio_limits_not_registered")
        if candidate.approach == "deterministic_lookup":
            reasons.add("research_arm_mismatch")
        if audit.integration is Integration.MOCK:
            reasons.add("evidence_is_mock")
        require(baseline.manifest_digest == plan.fallback_manifest, "finance_baseline_not_registered")
        if plan.task == "numeric_prediction" and not TRAINING_ENABLED:
            reasons.add("training_disabled")
        review = None
        if read_review is not None:
            try:
                review = read_review(name)
            except (OSError, sqlite3.Error, GefiModelError):
                reasons.add("independent_review_unavailable")
        if review is None:
            reasons.add("independent_review_missing")
        else:
            problems = _review_problems(review, dataset, plan, attempts, baseline, candidate, now)
            reasons.update(problems)
            if audit.allowed and not problems & {
                "review_binding_mismatch",
                "review_artifact_mismatch",
                "evaluation_not_independent",
                "independent_review_expired",
            }:
                reasons.update(_artifact_problems(access, name, review, attempts, read_artifact))
        if problem := _methodology_problem(read_methodology, access, name, method):
            reasons.add(problem)
        # Verify again after external review and before returning a decision that could be retained.
        final = inspect_dataset(dataset, access, self.now, read, guard)
        reasons.update(final.reasons)
        if final.integration is Integration.MOCK:
            reasons.add("evidence_is_mock")
        decided_at = self.now
        if not now <= final.checked_at <= decided_at < final.valid_until or not _same_authority(audit, final):
            reasons.add("input_changed_during_review")
        if review is not None and not review.evaluated_at <= decided_at < review.expires_at:
            reasons.add("independent_review_expired")
        candidate = candidate.model_copy(
            update={
                "source_problems": tuple(sorted(set(candidate.source_problems) | reasons)),
                "integration": Integration.MOCK
                if Integration.MOCK in (audit.integration, final.integration)
                else candidate.integration,
                "evidence_expires_at": min(
                    candidate.evidence_expires_at,
                    audit.valid_until,
                    final.valid_until,
                    review.expires_at if review else dataset.valid_until,
                ),
            }
        )
        contenders = () if candidate.approach == "deterministic_lookup" else (candidate,)
        domain: Domain = "research" if plan.task == "retrieval_explanation" else "quantitative"
        ranking = decide_portfolio(baseline, contenders, limits, decision_id=name, now=decided_at, eligible=(domain,))
        proposed = any(row.outcome == "propose" for domain in ranking.domains for row in domain.rows)
        if not proposed:
            reasons.update(
                r
                for decision in ranking.domains
                if decision.domain == domain
                for row in decision.rows
                if row.approach == candidate.approach
                for r in row.reasons
            )
        return Decision(
            outcome="candidate_for_review" if proposed else "no_go",
            reasons=tuple(sorted(reasons)),
            data=final,
            portfolio=ranking,
            rollback=FinanceRollback(
                plan=name, dataset=plan.dataset, keep=plan.fallback_manifest, retire=candidate.manifest_digest
            ),
        )


def _artifact_problems(
    access: Access, name: Digest, review: Review, attempts: tuple[Attempt, ...], read: ReadArtifact | None
) -> set[str]:
    if read is None:
        return {"review_artifact_unavailable"}
    reasons = set()
    for artifact in sorted({review.control_artifact, review.candidate_artifact}):
        sizes = {attempt.artifact_bytes for attempt in attempts if attempt.artifact == artifact}
        if len(sizes) != 1:
            reasons.add("review_artifact_size_mismatch")
            continue
        (size,) = sizes
        if size > MAX_REVIEW_ARTIFACT_BYTES:
            reasons.add("review_artifact_limit")
            continue
        try:
            stream = read(access, name, artifact)
            if stream is None:
                reasons.add("review_artifact_unavailable")
                continue
            with stream as source:
                checksum = hashlib.sha256()
                remaining = size
                while remaining:
                    chunk = source.read(min(ARTIFACT_CHUNK_BYTES, remaining))
                    if not isinstance(chunk, bytes) or not chunk or len(chunk) > min(ARTIFACT_CHUNK_BYTES, remaining):
                        break
                    checksum.update(chunk)
                    remaining -= len(chunk)
                if remaining or source.read(1) != b"":
                    reasons.add("review_artifact_size_mismatch")
                elif checksum.hexdigest() != artifact:
                    reasons.add("review_artifact_digest_mismatch")
        except (OSError, sqlite3.Error, GefiModelError):
            reasons.add("review_artifact_unavailable")
    return reasons


def _methodology_problem(read: ReadMethodology | None, access: Access, name: Digest, expected: Digest) -> Code | None:
    try:
        current = read(access, name) if read else None
    except (OSError, sqlite3.Error, GefiModelError):
        current = None
    if current is None:
        return "methodology_unavailable"
    return None if current == expected else "methodology_changed"


def _same_authority(before: Audit, after: Audit) -> bool:
    return before.authority_snapshot is not None and before.authority_snapshot == after.authority_snapshot


def _admission_problems(attempts: tuple[Attempt, ...], admissions: dict[str, Audit], current: Audit) -> set[str]:
    reasons = set()
    for attempt in attempts:
        before = admissions.get(attempt.configuration)
        if (
            before is None or not before.allowed or before.dataset != current.dataset
            or not before.checked_at <= attempt.started_at <= attempt.ended_at <= current.checked_at
            or not attempt.ended_at < before.valid_until
        ):  # fmt: skip
            reasons.add("attempt_admission_missing_or_stale")
        elif not _same_authority(before, current):
            reasons.add("attempt_authority_changed")
    return reasons


def _attempt_problems(plan: Plan, attempts: tuple[Attempt, ...]) -> set[str]:
    reasons = set()
    if {a.configuration for a in attempts} != plan.configurations.keys():
        reasons.add("attempt_history_incomplete")
    if any(None in (a.effort.wall_ms, a.effort.peak_memory_mb, a.effort.machine_microusd) for a in attempts):
        reasons.add("attempt_cost_unmeasured")
    if (
        len(attempts) > plan.budget.attempts
        or sum(a.effort.wall_ms or 0 for a in attempts) > plan.budget.wall_ms
        or max((a.effort.peak_memory_mb or 0 for a in attempts), default=0) > plan.budget.peak_memory_mb
        or sum(a.effort.machine_microusd or 0 for a in attempts) > plan.budget.machine_microusd
    ):
        reasons.add("research_budget_exceeded")
    return reasons


def _review_problems(
    review: Review,
    dataset: FinanceDataset,
    plan: Plan,
    attempts: tuple[Attempt, ...],
    baseline: Candidate,
    candidate: Candidate,
    now: Timestamp,
) -> set[str]:
    reasons = set()
    if (
        (review.dataset, review.plan, review.custody) != (plan.dataset, plan.identity(), dataset.custody_commitment)
        or review.baseline != digest(baseline.to_wire())
        or review.candidate != digest(candidate.to_wire())
        or review.attempts != digest([attempt.to_wire() for attempt in attempts])
        or any(
            (result.plan_digest, result.control, result.candidate)
            != (plan.independent_plan, baseline.manifest_digest, candidate.manifest_digest)
            for result in candidate.results.values()
        )
    ):
        reasons.add("review_binding_mismatch")
    if (
        not candidate.evaluator
        or not same(review.reviewer, candidate.evaluator)
        or same(review.reviewer, candidate.author)
        or same(review.reviewer, plan.author)
    ):
        reasons.add("evaluation_not_independent")
    latest = max(
        plan.registered_at, *(fold.custody.end for fold in dataset.folds.values()), *(a.ended_at for a in attempts)
    )
    if not latest <= review.evaluated_at <= now < review.expires_at:
        reasons.add("independent_review_expired")
    accepted = {
        (plan.configurations[a.configuration].role, plan.configurations[a.configuration].manifest, a.artifact)
        for a in attempts
        if a.state == "completed"
    }
    role = "retrieval" if plan.task == "retrieval_explanation" else "small_ml"
    if ("deterministic", baseline.manifest_digest, review.control_artifact) not in accepted or (
        role,
        candidate.manifest_digest,
        review.candidate_artifact,
    ) not in accepted:
        reasons.add("review_artifact_mismatch")
    if (role == "small_ml" and candidate.approach != "small_classifier") or (
        role == "retrieval" and candidate.approach not in ("lexical_retrieval", "graph_search", "reranking")
    ):
        reasons.add("research_arm_mismatch")
    if role == "retrieval" and candidate.approach in ("graph_search", "reranking"):
        # This plan format compares to a deterministic control only. A more complex retrieval arm needs
        # additional, independently registered comparisons with simpler retrieval approaches.
        reasons.add("simpler_retrieval_not_measured")
    if baseline.integration is Integration.MOCK:
        reasons.add("control_evidence_is_mock")
    domain: Domain = "quantitative" if role == "small_ml" else "research"
    for arm, configuration_role, code in (
        (baseline, "deterministic", "control_attempt_cost_incomplete"),
        (candidate, role, "candidate_attempt_cost_incomplete"),
    ):
        effort = arm.effort.get(domain)
        development = [
            item.effort for item in attempts if plan.configurations[item.configuration].role == configuration_role
        ]
        if effort is None or (
            effort.attempts < len(development)
            or (effort.wall_ms or 0) < sum(item.wall_ms or 0 for item in development)
            or (effort.machine_microusd or 0) < sum(item.machine_microusd or 0 for item in development)
            or (effort.peak_memory_mb or 0) < max((item.peak_memory_mb or 0 for item in development), default=0)
        ):
            reasons.add(code)
    return reasons
