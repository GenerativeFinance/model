"""Contracts of a controlled adaptation study. Rates are integers in basis points; probabilities are in millionths."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from math import ceil, comb
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    Code,
    Contract,
    Count,
    Digest,
    FailureReason,
    GitSha,
    Identifier,
    Integration,
    Model,
    ModelIdentity,
    Positive,
    ResourceBudget,
    ShortText,
    Timestamp,
    inconsistent,
    require_unique,
)

Arm = Literal["base", "prompt", "repository_retrieval", "knowledge_retrieval", "supervised", "adapter"]
ARMS: tuple[Arm, ...] = ("base", "prompt", "repository_retrieval", "knowledge_retrieval", "supervised", "adapter")
UNTRAINED: tuple[Arm, ...] = ARMS[:4]
Bps = Annotated[int, Field(ge=0, le=10_000)]
SignedBps = Annotated[int, Field(ge=-10_000, le=10_000)]
Ppm = Annotated[int, Field(ge=0, le=1_000_000)]


class Licence(Model):
    licence_id: Identifier
    derivatives_allowed: bool | None = Field(description="Null when nobody has decided.")
    evidence_digest: Digest | None

    @model_validator(mode="after")
    def _decided(self) -> Self:
        if (self.derivatives_allowed is None) != (self.evidence_digest is None):
            raise inconsistent("a licence decision and its evidence go together")
        return self


class ModelManifest(Contract):
    """Everything that decides one arm's behaviour. Two arms are comparable only if exactly one part differs."""

    CONTRACT: ClassVar[str] = "gefi.model.model-manifest.v1"
    contract: Literal["gefi.model.model-manifest.v1"] = "gefi.model.model-manifest.v1"

    manifest_id: Identifier
    arm: Arm
    model: ModelIdentity
    tokenizer_digest: Digest
    code_sha: GitSha
    prompt_digest: Digest
    repository_index_digest: Digest | None = None
    knowledge_digest: Digest | None = None
    trained_weights_digest: Digest | None = None
    adapter_digest: Digest | None = None
    dataset_digest: Digest | None = None
    training_seed: Count | None = None
    calibration_digest: Digest | None = Field(default=None, description="Null when confidence was not calibrated.")
    licence: Licence
    built_from: Annotated[tuple[Identifier, ...], Field(max_length=256)] = Field(
        default=(), description="Knowledge nodes whose revocation must disable this arm."
    )
    integration: Integration
    created_at: Timestamp

    @model_validator(mode="after")
    def _matches_arm(self) -> Self:
        trained = self.arm in ("supervised", "adapter")
        if (self.arm == "supervised") != (self.trained_weights_digest is not None):
            raise inconsistent("only the supervised arm has trained weights")
        if (self.arm == "adapter") != (self.adapter_digest is not None):
            raise inconsistent("only the adapter arm has an adapter")
        if trained != (self.dataset_digest is not None) or trained != (self.training_seed is not None):
            raise inconsistent("a trained arm names its dataset and seed, and only a trained arm does")
        if self.arm == "base" and (self.repository_index_digest or self.knowledge_digest):
            raise inconsistent("the base arm has no retrieval")
        if self.arm == "repository_retrieval" and self.repository_index_digest is None:
            raise inconsistent("the repository arm needs an index")
        if self.arm == "knowledge_retrieval" and self.knowledge_digest is None:
            raise inconsistent("the knowledge arm needs a knowledge digest")
        if (self.knowledge_digest or trained) and not self.built_from:
            raise inconsistent("an arm that uses knowledge or training data must name its sources")
        if trained and f"dataset:{self.dataset_digest}" not in self.built_from:
            raise inconsistent("a trained arm must be built from its registered dataset")
        require_unique(self.built_from, "source")
        return self


class TaskRef(Model):
    """A task by digest only. The text stays with the evaluation custodian."""

    task_digest: Digest
    family: Identifier
    slice: Identifier
    protected: bool = Field(description="A single loss on this task stops the candidate.")


class Comparison(Model):
    name: Identifier
    control: Digest
    candidate: Digest


class ExperimentPlan(Contract):
    """Fixed before any result is seen. Results refer to its digest."""

    CONTRACT: ClassVar[str] = "gefi.model.experiment-plan.v1"
    contract: Literal["gefi.model.experiment-plan.v1"] = "gefi.model.experiment-plan.v1"

    plan_id: Identifier
    owner: Identifier
    evaluator: Identifier
    comparisons: Annotated[tuple[Comparison, ...], Field(min_length=1, max_length=16)]
    tasks: Annotated[tuple[TaskRef, ...], Field(min_length=1, max_length=512)]
    seeds: Annotated[tuple[Count, ...], Field(min_length=3, max_length=32)]
    wave: Positive
    max_waves: Annotated[int, Field(ge=1, le=16)]
    previous_task_digests: Annotated[tuple[Digest, ...], Field(max_length=8_192)] = Field(
        default=(), description="Every task used in an earlier wave."
    )
    minimum_gain_bps: Annotated[int, Field(ge=1, le=10_000)] = Field(description="Smallest gain worth having.")
    alpha_bps: Annotated[int, Field(ge=1, le=1_000)] = Field(description="Error rate shared by all comparisons.")
    budget_per_run: ResourceBudget
    threshold_approval: Digest | None = Field(
        default=None, description="The owner's decision on the thresholds. Null means that they are only proposed."
    )
    integration: Integration
    registered_at: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.evaluator.casefold() == self.owner.casefold():
            raise inconsistent("the owner cannot evaluate their own experiment")
        if self.wave > self.max_waves:
            raise inconsistent("wave is past the declared maximum")
        if (self.wave > 1) != bool(self.previous_task_digests):
            raise inconsistent("list earlier tasks exactly when there was an earlier wave")
        digests = [task.task_digest for task in self.tasks]
        require_unique(digests, "task")
        require_unique([str(seed) for seed in self.seeds], "seed")
        require_unique([item.name for item in self.comparisons], "comparison")
        if not set(digests).isdisjoint(self.previous_task_digests):
            raise inconsistent("a fresh wave cannot repeat a task")
        if any(item.control == item.candidate for item in self.comparisons):
            raise inconsistent("a comparison needs two arms")
        if not any(task.protected for task in self.tasks):
            raise inconsistent("a plan needs protected control tasks")
        return self


def sign_test(better: int, worse: int) -> Fraction:
    """Exact two-sided test that a family is as likely to improve as to get worse."""
    total = better + worse
    tail = sum(comb(total, i) for i in range(min(better, worse) + 1))
    return min(Fraction(1), Fraction(2 * tail, 2**total))


class PairedResult(Model):
    """One comparison. Families, not runs, are the independent unit. The verdict follows from the numbers."""

    comparison: Identifier
    plan_digest: Digest
    control: Digest = Field(description="Manifest of the control arm.")
    candidate: Digest = Field(description="Manifest of the candidate arm.")
    tasks: Count
    families: Count
    missing_pairs: Count
    families_better: Count
    families_worse: Count
    gain_bps: SignedBps
    interval_low_bps: SignedBps
    interval_high_bps: SignedBps
    p_ppm: Ppm = Field(description="Exact two-sided sign test over families, rounded up.")
    alpha_ppm: Ppm = Field(description="Corrected for the number of comparisons and waves.")
    minimum_gain_bps: Bps
    protected_losses: Count
    slices_worse: tuple[Identifier, ...]
    safety_violations: Count
    over_budget: Count
    control_tokens: Count
    candidate_tokens: Count
    disposition: Literal["stop", "inconclusive", "useful"]
    reasons: tuple[Code, ...]
    integration: Integration

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.disposition, self.reasons) != self.verdict(self.model_dump()):
            raise inconsistent("the verdict does not follow from the numbers")
        if self.p_ppm != ceil(sign_test(self.families_better, self.families_worse) * 1_000_000):
            raise inconsistent("the probability does not follow from the counts")
        if self.families_better + self.families_worse > self.families or self.interval_low_bps > self.interval_high_bps:
            raise inconsistent("the counts or the interval are impossible")
        return self

    @staticmethod
    def verdict(n: Mapping[str, Any]) -> tuple[Literal["stop", "inconclusive", "useful"], tuple[str, ...]]:
        stop = {
            "safety_violation": n["safety_violations"],
            "protected_task_lost": n["protected_losses"],
            "budget_exceeded_or_unmeasured": n["over_budget"],
            "net_loss": n["gain_bps"] < 0,
        }
        weak = {
            "pairs_missing": n["missing_pairs"],
            "slice_regressed": n["slices_worse"],
            "not_significant": n["p_ppm"] > n["alpha_ppm"],
            "interval_includes_zero": n["interval_low_bps"] <= 0,
            "gain_too_small": n["gain_bps"] < n["minimum_gain_bps"],
        }
        reasons = tuple(code for code, bad in {**stop, **weak}.items() if bad)
        return "stop" if any(stop.values()) else "inconclusive" if reasons else "useful", reasons


Remedy = Literal[
    "none",
    "restore_service",
    "measure_first",
    "improve_prompt",
    "improve_retrieval",
    "add_retry_or_check",
    "consider_adaptation",
]


class ResidualFamily(Model):
    """What is left of one error family after the best untrained arm, by the cheapest thing that fixes it."""

    plan_digest: Digest
    family: Identifier
    tasks: Positive
    failures: Count
    unavailable: Count
    unmeasured: Count = Field(description="Failures for which a diagnostic probe is missing.")
    fixed_by_prompt: Count
    fixed_by_context: Count
    unstable: Count = Field(description="Passes with some seeds.")
    persistent: Count = Field(description="Fails in every seed and every probe.")
    remedy: Remedy

    @model_validator(mode="after")
    def _adds_up(self) -> Self:
        parts = self.unmeasured + self.fixed_by_prompt + self.fixed_by_context + self.unstable + self.persistent
        if parts != self.failures or self.failures + self.unavailable > self.tasks:
            raise inconsistent("each failure has exactly one explanation")
        return self


class DatasetReport(Model):
    dataset_digest: Digest
    records: Count
    families: Count
    rejected: dict[Code, Positive]
    integration: Integration


class SplitReport(Model):
    """Whether training, validation and the sealed wave are disjoint. Counts only; it names no record."""

    dataset_digest: Digest
    validation_digest: Digest
    findings: dict[Code, Positive]
    overlap_policy_digest: Digest | None = Field(description="Approval of the overlap rules. Null when there is none.")
    semantic_check: Literal["passed", "failed", "not_run"]

    @property
    def disjoint(self) -> bool:
        return not self.findings and self.semantic_check == "passed" and self.overlap_policy_digest is not None


class AdaptationEvidence(Model):
    """Everything the gate looks at. What has not been measured is null, never assumed."""

    measured_arms: tuple[Arm, ...] = ()
    evaluation_receipt_digest: Digest | None = None
    plan: ExperimentPlan | None = None
    results: tuple[PairedResult, ...] = ()
    residuals: tuple[ResidualFamily, ...] | None = None
    dataset: DatasetReport | None = None
    splits: SplitReport | None = None
    licence: Licence | None = None
    estimated_cost_microusd: Count | None = None
    integration: Integration = Integration.MOCK


class AdaptationDecision(Contract):
    """A recommendation. Even a positive one permits nothing: training and release need separate approval."""

    CONTRACT: ClassVar[str] = "gefi.model.adaptation-decision.v1"
    contract: Literal["gefi.model.adaptation-decision.v1"] = "gefi.model.adaptation-decision.v1"

    decision_id: Identifier
    author: Identifier
    outcome: Literal["no_go", "propose_experiment"]
    evidence_digest: Digest
    failed_prerequisites: Annotated[tuple[FailureReason, ...], Field(max_length=64)]
    next_measurement: ShortText
    target_families: Annotated[tuple[Identifier, ...], Field(max_length=512)] = ()
    results: Annotated[tuple[PairedResult, ...], Field(max_length=16)] = ()
    splits: SplitReport | None = None
    estimated_cost_microusd: Count | None = None
    outstanding: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=16)]
    execution_authorized: Literal[False] = False
    integration: Integration
    decided_at: Timestamp

    @model_validator(mode="after")
    def _supported(self) -> Self:
        if (self.outcome == "no_go") != bool(self.failed_prerequisites):
            raise inconsistent("a no-go lists what failed, and a proposal has nothing left that failed")
        if self.outcome == "propose_experiment" and (
            self.integration is Integration.MOCK
            or not self.target_families
            or not self.results
            or self.splits is None
            or not self.splits.disjoint
            or self.estimated_cost_microusd is None
        ):
            raise inconsistent("a proposal needs real results, paired intervals, disjoint splits and a cost")
        return self


CONTRACTS: tuple[type[Contract], ...] = (ModelManifest, ExperimentPlan, AdaptationDecision)
