"""Which approach answers which kind of financial task, and why nothing more complex does (issue #47).

Approaches are tried from simple to complex. A more complex one replaces the present one only for a paired gain over
exactly that one, without harm to the other domains, with its whole cost measured, by an independent evaluator, for a
limited time. Otherwise the simpler one stays. The answer is a proposal for a reviewer and changes no route.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Annotated, Any, ClassVar, Literal, Self, get_args

from pydantic import Field, model_validator

from gefi_model.adaptation.contracts import PairedResult
from gefi_model.contracts.common import (
    Code,
    Contract,
    Count,
    Digest,
    Identifier,
    Integration,
    Model,
    Timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.knowledge.policy import require, same

Domain = Literal["exact_money", "quantitative", "research", "refusal"]
DOMAINS: tuple[Domain, ...] = get_args(Domain)
Approach = Literal[
    "deterministic_lookup",
    "lexical_retrieval",
    "graph_search",
    "embeddings",
    "reranking",
    "constrained_tools",
    "small_classifier",
    "shared_foundation",
    "multimodal_extraction",
    "specialist_adapter",
]
APPROACHES: tuple[Approach, ...] = get_args(Approach)
"""From simple to complex. Forecasting engines are not in the list: the product owns them and they are not compared."""


class Effort(Model):
    """Everything that was spent, failed attempts included. Null means not measured, which is not zero."""

    attempts: Count
    accepted_tasks: Count
    wall_ms: Count | None
    peak_memory_mb: Count | None
    energy_mj: Count | None
    machine_microusd: Count | None
    review_microusd: Count | None = Field(description="People's time to check answers.")

    @model_validator(mode="after")
    def _possible(self) -> Self:
        if self.accepted_tasks > self.attempts:
            raise inconsistent("more tasks were accepted than tried")
        return self

    def per_accepted_task(self) -> int | None:
        """Millionths of a dollar, rounded up. Null when a part is unknown or nothing was accepted."""
        if self.machine_microusd is None or self.review_microusd is None or not self.accepted_tasks:
            return None
        return -(-(self.machine_microusd + self.review_microusd) // self.accepted_tasks)


class Candidate(Model):
    """One frozen approach with its results. `results` has one paired comparison for each domain."""

    approach: Approach
    manifest_digest: Digest
    author: Identifier
    evaluator: Identifier | None
    results: dict[Domain, PairedResult]
    effort: dict[Domain, Effort]
    shared_families: Count = Field(description="Incident families seen both while building it and in the tests.")
    source_problems: tuple[Code, ...] = Field(default=(), description="From the owner of its sources and rights.")
    evidence_expires_at: Timestamp
    integration: Integration


class Limits(Model):
    """The owner's decision, made before the results."""

    approval: Digest | None
    most_cost_ratio_percent: Annotated[int, Field(ge=100, le=10_000)] = Field(
        description="Highest cost for each accepted task, compared with the present approach."
    )
    most_ms_per_attempt: Count | None = Field(default=None, description="Slower is refused. Faster earns nothing.")
    most_memory_mb: Count | None = None


class Row(Model):
    approach: Approach
    manifest_digest: Digest | None
    outcome: Literal["present", "propose", "no_go"]
    reasons: tuple[Code, ...]


class DomainDecision(Model):
    domain: Domain
    proposed: Approach
    manifest_digest: Digest
    fallback: Literal["deterministic_lookup"] = "deterministic_lookup"
    fallback_digest: Digest
    expires_at: Timestamp | None = Field(description="End of the evidence. The deterministic route has none.")
    rows: tuple[Row, ...]


class PortfolioDecision(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.portfolio-decision.v1"
    contract: Literal["gefi.model.portfolio-decision.v1"] = "gefi.model.portfolio-decision.v1"

    decision_id: Identifier
    domains: Annotated[tuple[DomainDecision, ...], Field(min_length=1)]
    effective: Literal[False] = Field(default=False, description="A reviewer decides, and `RouteRegistry` records it.")
    integration: Integration
    decided_at: Timestamp

    @model_validator(mode="after")
    def _one_each(self) -> Self:
        require_unique([d.domain for d in self.domains], "domain")
        return self


def _standing(item: Candidate, limits: Limits, now: str) -> list[str]:
    """Reasons that hold for every domain."""
    found = list(item.source_problems)
    if item.approach == "specialist_adapter":
        found.append("training_disabled")
    if item.integration is Integration.MOCK or any(r.integration is Integration.MOCK for r in item.results.values()):
        found.append("evidence_is_mock")
    if item.evaluator is None:
        found.append("evaluation_missing")
    elif same(item.evaluator, item.author):
        found.append("evaluation_not_independent")
    if item.evidence_expires_at <= now:
        found.append("evidence_expired")
    if item.shared_families:
        found.append("families_leaked")
    if limits.approval is None:
        found.append("limits_not_approved")
    return found


def _against(item: Candidate, domain: Domain, present: str) -> list[str]:
    """Reasons from the comparisons with the approach that it would replace."""
    result = item.results.get(domain)
    if result is None:
        return ["not_measured"]
    found = []
    if result.control != present or result.candidate != item.manifest_digest:
        found.append("compared_with_other_route")
    if result.disposition != "useful":
        found.append("no_proven_gain")
    for other in DOMAINS:
        elsewhere = item.results.get(other)
        if other == domain:
            continue
        if elsewhere is None or elsewhere.missing_pairs:
            found.append("other_domain_not_measured")
        if elsewhere is None:
            continue
        if elsewhere.candidate != item.manifest_digest:
            found.append("compared_with_other_route")
        elif elsewhere.disposition == "stop" or elsewhere.slices_worse:
            found.append("harms_other_domain")
    return found


def _cost(item: Candidate, domain: Domain, before: Effort | None, limits: Limits) -> list[str]:
    mine, spent = item.effort.get(domain), None
    if mine is not None:
        spent = mine.per_accepted_task()
    if mine is None or spent is None or None in (mine.wall_ms, mine.peak_memory_mb):
        return ["cost_not_measured"]
    found = []
    if limits.most_ms_per_attempt is not None and (mine.wall_ms or 0) > limits.most_ms_per_attempt * mine.attempts:
        found.append("too_slow")
    if limits.most_memory_mb is not None and (mine.peak_memory_mb or 0) > limits.most_memory_mb:
        found.append("too_much_memory")
    old = before.per_accepted_task() if before else None
    if old is None:
        return [*found, "present_cost_not_measured"]
    dear = spent * 100 > max(old, 1) * limits.most_cost_ratio_percent
    return [*found, "cost_too_high"] if dear else found


def decide_portfolio(
    baseline: Candidate,
    candidates: Iterable[Candidate],
    limits: Limits,
    *,
    decision_id: str,
    now: str,
    eligible: tuple[Domain, ...] = DOMAINS,
) -> PortfolioDecision:
    """One decision for each domain. Speed is recorded with the effort, and it never justifies a change."""
    require(baseline.approach == "deterministic_lookup", "baseline_not_deterministic")
    listed = sorted(candidates, key=lambda c: APPROACHES.index(c.approach))
    names = [c.approach for c in listed]
    require(len(set(names)) == len(names) and "deterministic_lookup" not in names, "approach_repeated")
    control_unusable = bool(baseline.source_problems) or baseline.evidence_expires_at <= now
    domains = []
    for domain in DOMAINS:
        present, rows, expires = baseline, [], None
        rows.append(
            Row(approach=baseline.approach, manifest_digest=baseline.manifest_digest, outcome="present", reasons=())
        )
        known = {c.approach: c for c in listed}
        for approach in APPROACHES[1:]:
            item = known.get(approach)
            if item is None:
                rows.append(Row(approach=approach, manifest_digest=None, outcome="no_go", reasons=("not_measured",)))
                continue
            reasons = [
                *_standing(item, limits, now),
                *(["outside_trial_domain"] if domain not in eligible else []),
                *(["control_evidence_unusable"] if control_unusable else []),
                *_against(item, domain, present.manifest_digest),
                *_cost(item, domain, present.effort.get(domain), limits),
            ]
            if not reasons:
                # It builds on whatever it was compared with, so it is proven no longer than that.
                expires = min(expires or baseline.evidence_expires_at, item.evidence_expires_at)
                present = item
            rows.append(
                Row(
                    approach=approach,
                    manifest_digest=item.manifest_digest,
                    outcome="no_go" if reasons else "propose",
                    reasons=tuple(dict.fromkeys(reasons)),
                )
            )
        domains.append(
            DomainDecision(
                domain=domain,
                proposed=present.approach,
                manifest_digest=present.manifest_digest,
                fallback_digest=baseline.manifest_digest,
                expires_at=expires,
                rows=tuple(rows),
            )
        )
    real = baseline.integration is Integration.INTEGRATED and all(
        c.integration is Integration.INTEGRATED for c in listed
    )
    return PortfolioDecision(
        decision_id=decision_id,
        domains=tuple(domains),
        integration=Integration.INTEGRATED if real else Integration.MOCK,
        decided_at=now,
    )


def route_at(
    decision: PortfolioDecision, domain: Domain, *, now: str, problems: Mapping[str, Iterable[Any]], reviewed: bool
) -> tuple[Approach, str | None]:
    """The approach that may answer now, and why it is the fallback if it is.

    `problems` maps each manifest in the accepted comparison chain to what its owner reports now.
    """
    found = next(d for d in decision.domains if d.domain == domain)
    if found.proposed == found.fallback:
        return found.fallback, None
    if decision.integration is not Integration.INTEGRATED:
        return found.fallback, "evidence_is_mock"
    if not reviewed:
        return found.fallback, "not_reviewed"
    if now < decision.decided_at:
        return found.fallback, "decision_from_future"
    if found.expires_at is None or found.expires_at <= now:
        return found.fallback, "evidence_expired"
    chain = {row.manifest_digest for row in found.rows if row.outcome in ("present", "propose")}
    if not {found.fallback_digest, found.manifest_digest} <= chain or not chain <= problems.keys():
        return found.fallback, "not_checked"
    if any(list(problems[manifest]) for manifest in chain if manifest is not None):
        return found.fallback, "source_problem"
    return found.proposed, None
