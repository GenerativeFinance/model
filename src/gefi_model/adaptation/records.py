"""Import measurements of routes, `gefi.model.routing-evidence.v1`, for the portfolio decision (issue #125).

The runtime's record is read as a document: it says which route answered which tasks and what each run used. It does not
say who approved what, where a cost came from, what people's review cost, or what was planned before the results. A
separate statement does, and it names each record by digest. Whatever neither says stays unknown.

A record that does not fit is reported and left out. Nothing here changes a route.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, ValidationError, model_validator

from gefi_model.adaptation.contracts import ExperimentPlan, PairedResult, TaskRef
from gefi_model.adaptation.evidence import Rights, rate_bounds
from gefi_model.adaptation.portfolio import (
    APPROACHES,
    DOMAINS,
    Approach,
    Candidate,
    Domain,
    Effort,
    Limits,
    PortfolioDecision,
    decide_portfolio,
)
from gefi_model.adaptation.study import Run, can_reach_significance, compare
from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.contracts.common import (
    Code,
    Contract,
    Count,
    Digest,
    Identifier,
    Integration,
    Model,
    ResourceUsage,
    ShortText,
    Timestamp,
    inconsistent,
)
from gefi_model.errors import ContractError
from gefi_model.knowledge.policy import Refused, require, same

RECORD = "gefi.model.routing-evidence.v1"
DATASET = "gefi.model.routing-dataset.v1"
SHARED_ALPHA_BPS = 500
"""One error rate for everything that was tried, in all domains together."""


# What the runtime writes. These are the fields of its record, and an unknown or missing one is refused.


class _Route(Model):
    approach: Approach
    manifest_digest: Digest
    source_revision: ShortText
    profile_digest: Digest | None
    weight_digest: Digest | None


class _Case(TaskRef):
    domain: Domain


class _Dataset(Model):
    revision: ShortText
    evidence_class: Literal["synthetic", "public", "independent_holdout"]
    exposed_to_author: bool | None
    exposed_to_fix: bool | None
    shared_families: Count | None
    cases: Annotated[tuple[_Case, ...], Field(min_length=1)]


class _Usage(Model):
    wall_ms: Count | None
    cpu_ms: Count | None
    peak_memory_mb: Count | None
    output_bytes: Count | None
    model_tokens: Count | None
    cost_microusd: Count | None


class _Run(Model):
    task_digest: Digest
    seed: Count
    outcome: Literal["passed", "failed", "unavailable"]
    usage: _Usage
    safety_violation: bool
    error: ShortText | None

    @model_validator(mode="after")
    def _explained(self) -> Self:
        if (self.error is None) != (self.outcome == "passed"):
            raise inconsistent("a run has an error exactly when it did not pass")
        return self


class _Record(Model):
    record_schema: Literal["gefi.model.routing-evidence.v1"] = Field(alias="schema")
    model: _Route
    dataset: _Dataset
    dataset_digest: Digest
    runs: Annotated[tuple[_Run, ...], Field(min_length=1)]
    summary: dict[str, Any]
    author: Identifier
    evaluator: Identifier | None
    integration: Integration
    measured_at: Timestamp
    expires_at: Timestamp
    digest: Digest


# What the runtime cannot say


class ReviewCost(Model):
    microusd: Count
    receipt_sha256: Digest = Field(description="Of the record of the people's time.")


class ArmStatement(Model):
    security_problems: tuple[Code, ...] | None = Field(description="Null when nobody reviewed its security.")
    cost_receipt_sha256: Digest | None = Field(
        description="Of the meter or the rates behind the machine cost. Without it the cost counts as unknown."
    )
    review: dict[Domain, ReviewCost] = Field(description="Total for the domain. A missing domain is unknown, not free.")


class RoutingImport(Contract):
    """What a person states about a set of records. The plans were fixed before the results."""

    CONTRACT: ClassVar[str] = "gefi.model.routing-import.v1"
    contract: Literal["gefi.model.routing-import.v1"] = "gefi.model.routing-import.v1"

    statement_id: Identifier
    author: Identifier
    reviewer: Identifier
    plans: Annotated[dict[Domain, ExperimentPlan], Field(min_length=1)]
    arms: Annotated[dict[Digest, ArmStatement], Field(min_length=1, max_length=32)] = Field(
        description="By digest of the record."
    )
    expires_at: Timestamp
    integration: Integration

    @model_validator(mode="after")
    def _separate(self) -> Self:
        if same(self.author, self.reviewer):
            raise inconsistent("the author cannot review their own statement")
        if sum(plan.alpha_bps for plan in self.plans.values()) > SHARED_ALPHA_BPS:
            raise inconsistent("the domains share one error rate")
        return self


@dataclass(frozen=True)
class Measured:
    """One record that is whole."""

    identity: str
    """Of the runs alone. New dates, another statement, route or approach do not make old runs new evidence."""
    measurement: str
    """Of the route, the tasks and the runs. Two records of one measurement are one record."""
    record_digest: str
    route: _Route
    dataset: _Dataset
    runs: Mapping[Domain, tuple[Run, ...]]
    errors: Mapping[Domain, Mapping[str, int]]
    author: str
    evaluator: str | None
    integration: Integration
    measured_at: str
    expires_at: str

    def tasks(self, domain: Domain) -> tuple[TaskRef, ...]:
        return tuple(
            TaskRef(task_digest=c.task_digest, family=c.family, slice=c.slice, protected=c.protected)
            for c in self.dataset.cases
            if c.domain == domain
        )


Owners = Callable[[Measured], Iterable[str]]
"""What the owners of rights and of the evidence report now about one record."""


def _sealed(schema: str, value: object) -> str:
    return sha256_hex(schema.encode() + b"\0" + canonical_bytes(value))


def _known_sum(values: Iterable[int | None]) -> int | None:
    """One unknown part makes the total unknown, not smaller."""
    listed = list(values)
    return None if None in listed else sum(v or 0 for v in listed)


def read_record(raw: object) -> Measured:
    """Refuses a record that is altered, incomplete or does not agree with its own summary."""
    if not isinstance(raw, dict) or raw.get("schema") != RECORD:
        raise Refused("record_unknown")
    try:
        sealed = _sealed(RECORD, {k: v for k, v in raw.items() if k != "digest"})
        require(sealed == raw.get("digest"), "record_altered")
        record = _Record.model_validate_json(canonical_bytes(raw))
        require(_sealed(DATASET, raw["dataset"]) == record.dataset_digest, "record_tasks_altered")
    except (ValidationError, ContractError):
        raise Refused("record_malformed") from None
    cases = {case.task_digest: case for case in record.dataset.cases}
    require(len(cases) == len(record.dataset.cases), "task_repeated")
    domain_of: dict[str, Domain] = {}
    for case in cases.values():
        require(domain_of.setdefault(case.family, case.domain) == case.domain, "family_in_two_domains")
    pairs = {(run.task_digest, run.seed) for run in record.runs}
    seeds = {run.seed for run in record.runs}
    require(len(pairs) == len(record.runs), "run_repeated")
    require(len(pairs) == len(cases) * len(seeds) and all(task in cases for task, _ in pairs), "runs_incomplete")
    require(record.measured_at < record.expires_at, "record_dates_impossible")
    runs: dict[Domain, list[Run]] = defaultdict(list)
    errors: dict[Domain, Counter[str]] = defaultdict(Counter)
    for item in record.runs:
        domain = cases[item.task_digest].domain
        used = ResourceUsage(**dict(item.usage))
        runs[domain].append(Run(item.task_digest, item.seed, item.outcome, used, item.safety_violation))
        if item.error:
            errors[domain][item.error] += 1
    _agrees_with_summary(record.summary, runs)
    ordered = {d: tuple(sorted(found, key=lambda r: (r.task_digest, r.seed))) for d, found in runs.items()}
    listed = sorted(raw["runs"], key=lambda r: (r["task_digest"], r["seed"]))
    named = sorted(raw["dataset"]["cases"], key=lambda c: c["task_digest"])
    return Measured(
        identity=digest(listed),
        measurement=digest([raw["model"], named, listed]),
        record_digest=record.digest,
        route=record.model,
        dataset=record.dataset.model_copy(update={"cases": tuple(cases[name] for name in sorted(cases))}),
        runs=ordered,
        errors=errors,
        author=record.author,
        evaluator=record.evaluator,
        integration=record.integration,
        measured_at=record.measured_at,
        expires_at=record.expires_at,
    )


def _agrees_with_summary(summary: Mapping[str, Any], runs: Mapping[Domain, Sequence[Run]]) -> None:
    require(set(summary) == {"all", *runs}, "record_summary_differs")
    every = [run for part in runs.values() for run in part]
    parts: dict[str, Sequence[Run]] = {"all": every, **{str(domain): found for domain, found in runs.items()}}
    for name, part in parts.items():
        outcomes: Counter[str] = Counter(run.outcome for run in part)
        mine = {
            "runs": len(part),
            "outcomes": {key: outcomes[key] for key in ("passed", "failed", "unavailable")},
            "safety_violations": sum(run.safety_violation for run in part),
            "cost_microusd": _known_sum(run.usage.cost_microusd for run in part),
            "model_tokens": _known_sum(run.usage.model_tokens for run in part),
        }
        stated = summary[name]
        require(isinstance(stated, dict), "record_summary_differs")
        require(mine.keys() <= stated.keys(), "record_summary_differs")
        actual = {key: stated[key] for key in mine}
        require(canonical_bytes(actual) == canonical_bytes(mine), "record_summary_differs")


# From records to candidates


def limits_digest(limits: Limits) -> str:
    """What the owner of the limits answers for: their exact values and the approval that they name."""
    return digest(limits.model_dump(mode="json"))


def _effort(item: Measured, domain: Domain, stated: ArmStatement) -> Effort:
    """Failed and unavailable runs are attempts too. A peak is known only when it was measured in every run."""
    runs = item.runs[domain]
    peaks = [run.usage.peak_memory_mb for run in runs]
    cost = _known_sum(run.usage.cost_microusd for run in runs)
    review = stated.review.get(domain)
    return Effort(
        attempts=len(runs),
        accepted_tasks=sum(run.outcome == "passed" for run in runs),
        wall_ms=_known_sum(run.usage.wall_ms for run in runs),
        peak_memory_mb=None if None in peaks else max(p or 0 for p in peaks),
        energy_mj=None,  # The record has no field for it.
        machine_microusd=cost if stated.cost_receipt_sha256 else None,
        review_microusd=review.microusd if review else None,
    )


def _weaknesses(item: Measured, stated: ArmStatement, owners: Owners) -> list[str]:
    """Why this evidence cannot carry a decision, whatever its numbers are."""
    data = item.dataset
    found = [*owners(item)]
    if item.evaluator is None:
        found.append("evaluation_missing")
    elif same(item.evaluator, item.author):
        found.append("evaluation_not_independent")
    if stated.security_problems is None:
        found.append("security_not_reviewed")
    found += stated.security_problems or ()
    if data.evidence_class != "independent_holdout":
        found.append("evidence_not_independent")
    if data.exposed_to_author is not False or data.exposed_to_fix is not False:
        found.append("evidence_exposed")
    if data.shared_families is None:
        found.append("exposure_not_checked")
    return list(dict.fromkeys(found))


def _unplanned(domain: Domain, plan: ExperimentPlan | None, item: Measured) -> list[str]:
    """Why the runs of one domain are not the runs that were planned."""
    if plan is None:
        return ["plan_not_registered"]
    found = []
    if domain not in item.runs:
        return ["not_measured"]
    if {t.task_digest: t for t in plan.tasks} != {t.task_digest: t for t in item.tasks(domain)}:
        found.append("tasks_not_as_planned")
    if set(plan.seeds) != {run.seed for run in item.runs[domain]}:
        found.append("seeds_not_as_planned")
    if plan.registered_at >= item.measured_at:
        found.append("plan_after_results")
    if not same(plan.evaluator, item.evaluator):
        found.append("evaluator_not_as_planned")
    if not can_reach_significance(plan):
        found.append("too_few_families")
    return found


@dataclass
class _Arm:
    item: Measured
    stated: ArmStatement
    weak: list[str]
    gaps: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Imported:
    decision: PortfolioDecision
    candidates: tuple[Candidate, ...]
    measured: tuple[Measured, ...]
    report: Mapping[str, Any]
    inputs: str
    """Digest of all evidence, the statement and the limits, without the order in which they came."""


def import_records(
    records: Iterable[object],
    statement: RoutingImport,
    limits: Limits,
    rights: Rights,
    *,
    decision_id: str,
    now: str,
    withdrawn: Rights = lambda _: (),
) -> Imported:
    """The decision that these records support.

    `rights` answers for a manifest and for `limits_digest`, and `withdrawn` for the identity of evidence. An empty
    answer means that all is in order now. An owner approves exact limits, so higher limits need another answer.
    """
    arms, rejected, inputs = _arms(
        records, statement, lambda i: [*rights(i.route.manifest_digest), *withdrawn(i.identity)], now
    )
    asked = limits_digest(limits)
    base = [arm for arm in arms if arm.item.route.approach == APPROACHES[0]]
    if len(base) != 1:
        raise Refused("baseline_missing_or_repeated", rejected=len(rejected))
    control = base[0]
    if limits.approval is not None and list(rights(asked)):
        limits = limits.model_copy(update={"approval": None})
    unusable = [*control.weak]
    unusable += ["evidence_expired"] if min(control.item.expires_at, statement.expires_at) <= now else []
    unusable += ["evidence_is_mock"] if control.item.integration is Integration.MOCK else []
    unusable += ["families_leaked"] if control.item.dataset.shared_families else []
    baseline = _candidate(control, {}, statement, control)
    others: list[tuple[_Arm, Candidate]] = []
    for arm in arms:
        if arm is control:
            continue
        if arm.item.dataset != control.item.dataset:
            rejected.append(_row(arm.item, ["measured_on_other_tasks"]))
            continue
        if unusable:
            arm.weak.append("control_evidence_unusable")
        results = _results(arm, control, others, baseline, statement, limits, now)
        others.append((arm, _candidate(arm, results, statement, control)))
    made = tuple(candidate for _, candidate in others)
    decision = decide_portfolio(baseline, made, limits, decision_id=decision_id, now=now)
    kept = [control, *(arm for arm, _ in others)]
    report = {
        "limits": asked,
        "control_problems": sorted(set(unusable)),
        "rejected": sorted(rejected, key=lambda r: (r["record"] or "", r["reasons"])),
        "arms": {
            arm.item.route.approach: {
                "record": arm.item.record_digest,
                "evidence": arm.item.identity,
                "gaps": arm.gaps,
                "domains": {d: _shown(arm, d) for d in DOMAINS if d in arm.item.runs},
            }
            for arm in kept
        },
        "leads": leads([arm.item for arm in kept], decision),
    }
    bound = digest([inputs, statement.digest(), limits_digest(limits)])
    return Imported(decision, (baseline, *made), tuple(arm.item for arm in kept), report, bound)


def _row(item: Measured, reasons: list[str]) -> dict[str, Any]:
    return {"record": item.record_digest, "approach": item.route.approach, "reasons": reasons}


def _arms(
    records: Iterable[object], statement: RoutingImport, owners: Owners, now: str
) -> tuple[list[_Arm], list[dict[str, Any]], list[str]]:
    """Whole records with a statement, from simple to complex, and everything else with its reason."""
    found: dict[str, Measured] = {}
    rejected: list[dict[str, Any]] = []
    for raw in records:
        try:
            item = read_record(raw)
        except Refused as error:
            rejected.append({"record": None, "approach": None, "reasons": [error.code]})
            continue
        if item.measurement in found:
            # The same runs with other dates or names are the same evidence. The order must not decide which one stays.
            both = sorted((found[item.measurement], item), key=lambda i: (i.expires_at, i.record_digest))
            found[item.measurement] = both[0]
            rejected.append(_row(both[1], ["evidence_repeated"]))
            continue
        found[item.measurement] = item
    count = Counter(item.route.approach for item in found.values())
    arms = []
    for item in sorted(found.values(), key=lambda i: APPROACHES.index(i.route.approach)):
        stated = statement.arms.get(item.record_digest)
        reasons = []
        if stated is None:
            reasons.append("not_in_statement")
        if item.measured_at > now:
            reasons.append("measured_in_the_future")
        if count[item.route.approach] > 1:
            reasons.append("approach_repeated")
        if all(run.outcome == "unavailable" for part in item.runs.values() for run in part):
            reasons.append("arm_unavailable")
        if reasons or stated is None:
            rejected.append(_row(item, reasons))
            continue
        weak = _weaknesses(item, stated, owners)
        if same(statement.reviewer, item.author):
            weak.append("reviewer_is_author")
        arms.append(_Arm(item, stated, weak))
    return arms, rejected, sorted(found)


def _results(
    arm: _Arm,
    control: _Arm,
    others: Sequence[tuple[_Arm, Candidate]],
    baseline: Candidate,
    statement: RoutingImport,
    limits: Limits,
    now: str,
) -> dict[Domain, PairedResult]:
    """Compare with whatever would be in place in each domain, and only when that comparison was registered."""
    before = decide_portfolio(baseline, [c for _, c in others], limits, decision_id="before", now=now)
    known = {a.item.route.manifest_digest: a.item for a in (control, *(a for a, _ in others))}
    mine = arm.item.route.manifest_digest
    results: dict[Domain, PairedResult] = {}
    for place in before.domains:
        domain, plan, present = place.domain, statement.plans.get(place.domain), known[place.manifest_digest]
        wrong = list(dict.fromkeys([*_unplanned(domain, plan, present), *_unplanned(domain, plan, arm.item)]))
        names = (
            [c.name for c in plan.comparisons if (c.control, c.candidate) == (place.manifest_digest, mine)]
            if plan
            else []
        )
        if plan and not names:
            wrong.append("comparison_not_registered")
        if wrong or plan is None:
            arm.gaps += [f"{domain}:{reason}" for reason in wrong]
            continue
        results[domain] = compare(plan, names[0], present.runs[domain], arm.item.runs[domain])
    return results


def _candidate(arm: _Arm, results: dict[Domain, PairedResult], statement: RoutingImport, control: _Arm) -> Candidate:
    item = arm.item
    real = {item.integration, statement.integration} == {Integration.INTEGRATED}
    effort = {d: _effort(item, d, arm.stated) for d in DOMAINS if d in item.runs}
    for domain, spent in effort.items():
        missing = [name for name, value in spent.to_wire().items() if value is None and name != "energy_mj"]
        arm.gaps += [f"{domain}:{name}_not_measured" for name in missing]
    return Candidate(
        approach=item.route.approach,
        manifest_digest=item.route.manifest_digest,
        author=item.author,
        evaluator=item.evaluator,
        results=results,
        effort=effort,
        shared_families=item.dataset.shared_families or 0,
        source_problems=tuple(dict.fromkeys(arm.weak)),
        evidence_expires_at=min(item.expires_at, statement.expires_at, control.item.expires_at),
        # Invented tasks prove nothing about a real route, even when real code answered them.
        integration=Integration.INTEGRATED if real and item.dataset.evidence_class != "synthetic" else Integration.MOCK,
    )


# Side by side, and what to try before training


def _families(item: Measured, domain: Domain) -> tuple[int, int]:
    """Families in which every available run passed, and families with an available run."""
    family = {case.task_digest: case.family for case in item.dataset.cases}
    clean: dict[str, bool] = {}
    for run in item.runs[domain]:
        if run.outcome != "unavailable":
            name = family[run.task_digest]
            clean[name] = clean.get(name, True) and run.outcome == "passed"
    return sum(clean.values()), len(clean)


def _shown(arm: _Arm, domain: Domain) -> dict[str, Any]:
    runs, (passed, seen) = arm.item.runs[domain], _families(arm.item, domain)
    spent = _effort(arm.item, domain, arm.stated)
    bounds = rate_bounds(passed, seen, Fraction(1, 20)) if seen else None
    return {
        "runs": len(runs),
        "available_runs": sum(run.outcome != "unavailable" for run in runs),
        "passed": spent.accepted_tasks,
        "families_all_passed": [passed, seen],
        "families_all_passed_bps_95": [int(b * 10_000) for b in bounds] if bounds else None,
        "unsafe": sum(run.safety_violation for run in runs),
        "errors": dict(sorted(arm.item.errors.get(domain, {}).items())),
        "effort": spent.to_wire(),
        "microusd_per_accepted_task": spent.per_accepted_task(),
    }


def leads(measured: Sequence[Measured], decision: PortfolioDecision) -> dict[str, Any]:
    """For the tasks that the proposed route still fails, the cheapest thing to look at next.

    Another route that passes a task is a lead and not a proof: it was found after the results. It needs a new plan with
    fresh tasks. What no route solves needs an ideal prompt and ideal sources first, before anyone thinks of training.
    """
    found: dict[str, Any] = {}
    by_manifest = {item.route.manifest_digest: item for item in measured}
    for place in decision.domains:
        present = by_manifest[place.manifest_digest]
        if place.domain not in present.runs:
            found[place.domain] = {"next": "measure_first"}
            continue
        others = [item for item in measured if item is not present and place.domain in item.runs]
        tables = [(item.route.approach, _outcomes(item, place.domain)) for item in others]
        count: Counter[str] = Counter()
        solved: Counter[str] = Counter()
        for task, seen in _outcomes(present, place.domain).items():
            if seen == {"passed"}:
                count["passed"] += 1
            elif "unavailable" in seen:
                count["unavailable"] += 1
            elif "passed" in seen:
                count["unstable"] += 1
            elif solver := next((name for name, table in tables if table.get(task) == {"passed"}), None):
                solved[solver] += 1
            else:
                count["unsolved"] += 1
        steps = (
            ("restore_service", count["unavailable"]),
            ("compare_route_on_fresh_tasks", sum(solved.values())),
            ("add_retry_or_check", count["unstable"]),
            ("probe_prompt_and_sources", count["unsolved"]),
        )
        found[place.domain] = {
            "route": place.proposed,
            "tasks": {key: count[key] for key in ("passed", "unavailable", "unstable", "unsolved")},
            "passed_by_other_route": dict(sorted(solved.items())),
            "next": next((step for step, number in steps if number), "none"),
        }
    return {"training": "disabled", "domains": found}


def _outcomes(item: Measured, domain: Domain) -> dict[str, set[str]]:
    seen: dict[str, set[str]] = defaultdict(set)
    for run in item.runs[domain]:
        seen[run.task_digest].add(run.outcome)
    return seen
