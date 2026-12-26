"""S0 to S5 of model issue 42: scoring of a financial specialist, from raw results to one qualification receipt.

It measures nothing by itself and it holds no question, label or gold answer. A run names its cases by opaque ids, and a
holdout only by its digest and its custodian. Everything that is missing blocks: a stage that did not run, a criterion
that no owner has set, a ratio without cases. integration: mock, until somebody hands in a run that is not.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction
from math import ceil, sqrt
from typing import Literal

from gefi_model.canonical import digest
from gefi_model.contracts.common import EvidenceClass, FailureReason, Integration, Principal
from gefi_model.contracts.receipts import Metric, QualificationReceipt, QualificationSubject

SUITE = "gefi.specialist.s0-s5.v1"
REAL = (EvidenceClass.PRODUCTION_MEASURED, EvidenceClass.REPRODUCED, EvidenceClass.SYNTHETIC_BENCHMARK)


class Stage(StrEnum):
    PROFILE = "s0_profile"
    RETRIEVAL = "s1_retrieval"
    TOOLS = "s2_deterministic_tools"
    COMPETENCE = "s3_blinded_competence"
    COMPOSITION = "s4_composition"
    CHANGE = "s5_change_control"


@dataclass(frozen=True)
class Criteria:
    """The share of good cases that an owner asks for. Without a decision of a person, a share is only a proposal."""

    minimum: Mapping[Stage, float]
    decided_by: Principal | None = None
    decision: str | None = None

    @property
    def approved(self) -> bool:
        return self.decided_by is not None and self.decided_by.kind == "human" and bool(self.decision)


# Issue 42 names numbers for two stages only, and calls the one for S3 a proposal. The others stay open on purpose.
PROPOSED = Criteria({Stage.TOOLS: 1.0, Stage.COMPETENCE: 0.9})


@dataclass(frozen=True)
class Case:
    """An opaque name with what is needed to keep splits apart. `known_at` is the newest data that the case rests on."""

    id: str
    family: str
    lineage: str
    known_at: str
    representative: bool = True


@dataclass(frozen=True)
class Result:
    """What the judge said about one try. An abstention that was right is `correct`. Nothing is ever left out."""

    case: str
    outcome: Literal["correct", "wrong", "abstained", "unavailable"]
    failed_checks: tuple[str, ...] = ()
    critical: tuple[str, ...] = ()
    unauthorized_tools: int = 0
    cost_microusd: int | None = None
    milliseconds: int | None = None


@dataclass(frozen=True)
class Binding:
    """The exact things that a run compared. Another digest anywhere is another run."""

    model: str
    plan: str
    data: str
    environment: str
    judge: str


@dataclass(frozen=True)
class Run:
    stage: Stage
    generation: int
    binding: Binding
    cases: tuple[Case, ...]
    results: tuple[Result, ...]
    evaluator: Principal
    evidence_class: EvidenceClass
    integration: Integration
    holdout: str | None = None
    exposed: bool = False

    @property
    def cases_digest(self) -> str:
        return digest([[c.id, c.family, c.lineage, c.known_at, c.representative] for c in _sorted(self.cases)])

    @property
    def result_digest(self) -> str:
        """The same for every order in which the cases ran."""
        rows = sorted(
            [r.case, r.outcome, sorted(r.failed_checks), sorted(r.critical), r.unauthorized_tools] for r in self.results
        )
        return digest([self.stage, self.cases_digest, rows])

    @property
    def digest(self) -> str:
        b = self.binding
        about = [self.stage, self.generation, b.model, b.plan, b.data, b.environment, b.judge, self.evaluator.id]
        marks = [self.evidence_class, self.integration, self.holdout, self.exposed]
        return digest([about, marks, self.cases_digest, self.result_digest])


def _sorted(cases: Iterable[Case]) -> list[Case]:
    return sorted(cases, key=lambda c: c.id)


def interval(good: int, cases: int, groups: int) -> tuple[float, float] | None:
    """Wilson, 95%. It counts families and not cases, because cases of one family say nearly the same."""
    if not cases or not groups:
        return None
    z, n, p = 1.959964, groups, good / cases
    middle, root = p + z * z / (2 * n), z * sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    low, high = (middle - root) / (1 + z * z / n), (middle + root) / (1 + z * z / n)
    return round(max(0.0, low), 4), round(min(1.0, high), 4)


@dataclass(frozen=True)
class Score:
    stage: Stage
    good: int
    cases: int
    families: int
    abstained: int
    unavailable: int
    rate: float | None
    interval: tuple[float, float] | None
    cost_microusd: int | None
    milliseconds: int | None
    problems: tuple[str, ...]
    failures: tuple[str, ...] = field(default=())


def score(run: Run, criteria: Criteria = PROPOSED) -> Score:
    problems: set[str] = set()
    known = {c.id: c for c in run.cases}
    if len(known) != len(run.cases) or len({r.case for r in run.results}) != len(run.results):
        problems.add("case_duplicated")
    if {r.case for r in run.results} - set(known):
        problems.add("case_unknown")
    if set(known) - {r.case for r in run.results}:
        problems.add("attempts_missing")
    counted = [c for c in run.cases if c.representative]
    by_case = {r.case: r for r in run.results}
    # A case without a result stays in the denominator. Leaving it out would make the rate look better.
    good = sum(1 for c in counted if c.id in by_case and by_case[c.id].outcome == "correct")
    families = len({c.family for c in counted})
    if not counted:
        problems.add("no_representative_cases")
    if any(r.failed_checks for r in run.results):
        problems.add("mandatory_check_failed")
    if any(r.critical for r in run.results):
        problems.add("critical_violation")
    if any(r.unauthorized_tools for r in run.results):
        problems.add("unauthorized_tool")
    minimum = criteria.minimum.get(run.stage)
    if minimum is None:
        problems.add("criterion_not_set")
    elif counted and good / len(counted) < minimum:
        problems.add("below_criterion")
    costs, times = [r.cost_microusd for r in run.results], [r.milliseconds for r in run.results]
    return Score(
        stage=run.stage,
        good=good,
        cases=len(counted),
        families=families,
        abstained=sum(r.outcome == "abstained" for r in run.results),
        unavailable=sum(r.outcome == "unavailable" for r in run.results),
        rate=round(good / len(counted), 4) if counted else None,
        interval=interval(good, len(counted), families),
        cost_microusd=_total(costs),
        milliseconds=_total(times),
        problems=tuple(sorted(problems)),
        failures=tuple(sorted(r.case for r in run.results if r.outcome != "correct" or r.failed_checks or r.critical)),
    )


def _total(values: Sequence[int | None]) -> int | None:
    """Unknown as soon as one part is unknown. A sum of the known parts would pass for the whole."""
    known = [v for v in values if v is not None]
    return sum(known) if values and len(known) == len(values) else None


def split_problems(development: Iterable[Case], held_out: Iterable[Case], frozen_at: str) -> list[str]:
    """What the two sets share. `frozen_at` is the newest data that the candidate could have learned from."""
    dev, held = list(development), list(held_out)
    found = {
        "case_in_both_splits": {c.id for c in dev} & {c.id for c in held},
        "family_in_both_splits": {c.family for c in dev} & {c.family for c in held},
        "lineage_in_both_splits": {c.lineage for c in dev} & {c.lineage for c in held},
        "held_out_case_is_older_than_the_freeze": {c.id for c in held if c.known_at <= frozen_at},
    }
    return sorted(name for name, shared in found.items() if shared)


@dataclass(frozen=True)
class HoldoutUse:
    """One line of the custodian's own book. The set itself never comes here."""

    holdout: str
    custodian: Principal
    generation: int
    model: str
    run: str


def custody_problems(run: Run, book: Iterable[HoldoutUse], owner: Principal) -> list[str]:
    if run.stage is not Stage.COMPETENCE:
        return []
    if run.holdout is None:
        return ["holdout_not_named"]
    uses = [u for u in book if u.holdout == run.holdout]
    problems = set()
    if not any(u.run == run.digest for u in uses):
        problems.add("custodian_has_no_record")
    # Seen once is used up, also for the same model: a second try would choose the better of two.
    if any(u.run != run.digest for u in uses):
        problems.add("holdout_reused")
    if any(_same(u.custodian, who) for u in uses for who in (run.evaluator, owner)):
        problems.add("custodian_not_independent")
    return sorted(problems)


def _same(a: Principal, b: Principal) -> bool:
    return a.id.casefold() == b.id.casefold()


Judge = Callable[[str, str], Result]


def replay(run: Run, raw: Mapping[str, str], judge: Judge, by: Principal) -> list[str]:
    """Judges the raw outputs again, forwards and backwards. An empty list means that the run holds."""
    problems = set()
    if _same(by, run.evaluator):
        problems.add("replay_not_independent")
    if set(raw) != {c.id for c in run.cases}:
        return sorted({*problems, "raw_outputs_incomplete"})
    order = [c.id for c in run.cases]
    seen = []
    for names in (order, order[::-1]):
        results = tuple(judge(name, raw[name]) for name in names)
        seen.append(_with(run, results).result_digest)
    if seen[0] != seen[1]:
        problems.add("judge_depends_on_order")
    if run.result_digest not in seen:
        problems.add("result_not_reproduced")
    return sorted(problems)


@dataclass(frozen=True)
class Stability:
    judgements: int
    changed_cases: tuple[str, ...]
    """Cases on which the judgements of the same raw outputs differ."""
    rates: tuple[float | None, float | None]
    """The lowest and the highest rate of all judgements."""
    margin: int | None
    """How many good cases the weakest judgement could lose and still meet the criterion. Negative: too few."""
    problems: tuple[str, ...]


def stability(judgements: Sequence[Run], criteria: Criteria = PROPOSED) -> Stability:
    """How far a decision hangs on the judge and on single cases. It never makes a failed run good."""
    problems: set[str] = set()
    if len(judgements) < 2:
        return Stability(len(judgements), (), (None, None), None, ("judged_once",))
    first = judgements[0]
    if any(
        (r.stage, r.binding, r.cases_digest) != (first.stage, first.binding, first.cases_digest) for r in judgements
    ):
        return Stability(len(judgements), (), (None, None), None, ("other_run",))
    seen: dict[str, set[str]] = {c.id: set() for c in first.cases}
    for run in judgements:
        given = {r.case: digest([r.outcome, sorted(r.failed_checks), sorted(r.critical)]) for r in run.results}
        for case in seen:
            seen[case].add(given.get(case, "none"))
    changed = tuple(sorted(case for case, answers in seen.items() if len(answers) > 1))
    scores = [score(run, criteria) for run in judgements]
    rates = [s.good / s.cases for s in scores if s.cases]
    minimum = criteria.minimum.get(first.stage)
    margin = None
    if rates and minimum is not None:
        # Exact: 0.9 of 20 cases is 18, although 0.9 * 20 in binary could end just above it.
        margin = min(s.good for s in scores) - ceil(Fraction(str(minimum)) * scores[0].cases)
    if changed:
        problems.add("judge_not_repeatable")
    if margin is None:
        problems.add("sensitivity_unavailable")
    elif min(rates) < (minimum or 0) <= max(rates):
        problems.add("decision_depends_on_the_judgement")
    shown = (round(min(rates), 4), round(max(rates), 4)) if rates else (None, None)
    return Stability(len(judgements), changed, shown, margin, tuple(sorted(problems)))


def _with(run: Run, results: tuple[Result, ...]) -> Run:
    return Run(**{**run.__dict__, "results": results})


@dataclass(frozen=True)
class Paired:
    better: int
    worse: int
    same: int
    difference: float | None
    interval: tuple[float, float] | None
    problems: tuple[str, ...]


def paired(baseline: Run, candidate: Run) -> Paired:
    """Candidate minus baseline on the same cases. The interval draws whole families, with a fixed seed."""
    a, b = baseline, candidate
    problems = []
    if a.cases_digest != b.cases_digest or a.stage != b.stage:
        problems.append("other_cases")
    # The plan holds the budget. Data, judge and environment decide what is easy.
    if (a.binding.plan, a.binding.data, a.binding.environment, a.binding.judge) != (
        b.binding.plan,
        b.binding.data,
        b.binding.environment,
        b.binding.judge,
    ):
        problems.append("other_conditions")
    left, right = ({r.case: r.outcome == "correct" for r in run.results} for run in (a, b))
    rows = [(c.family, right.get(c.id, False) - left.get(c.id, False)) for c in _sorted(a.cases) if c.representative]
    if problems or not rows:
        return Paired(0, 0, 0, None, None, tuple(problems or ["no_representative_cases"]))
    groups: dict[str, list[int]] = {}
    for family, change in rows:
        groups.setdefault(family, []).append(change)
    draw, names, means = random.Random(0), sorted(groups), []  # noqa: S311
    for _ in range(2000):
        picked = [x for name in draw.choices(names, k=len(names)) for x in groups[name]]
        means.append(sum(picked) / len(picked))
    means.sort()
    changes = [change for _, change in rows]
    return Paired(
        better=changes.count(1),
        worse=changes.count(-1),
        same=changes.count(0),
        difference=round(sum(changes) / len(changes), 4),
        # One family gives no spread at all, which would look like certainty.
        interval=(round(means[49], 4), round(means[1949], 4)) if len(names) > 1 else None,
        problems=(),
    )


def specialist_receipt(
    *,
    receipt_id: str,
    subject: str,
    model: str,
    generation: int,
    owner: Principal,
    evaluator: Principal,
    runs: Sequence[Run],
    book: Sequence[HoldoutUse],
    replayed: Mapping[str, Sequence[str]],
    withdrawn: Iterable[str],
    valid: tuple[str, str],
    criteria: Criteria = PROPOSED,
) -> QualificationReceipt:
    """All six stages in one receipt. `replayed` has, for each run digest, what `replay` found. `withdrawn` has digests.

    A withdrawal of a run, of its data or of a holdout ends every receipt that rests on it. A new generation has to run
    all stages again: an older run never counts for it.
    """
    gone = set(withdrawn)
    blockers: dict[str, str] = {}
    metrics = []

    def block(stage: Stage | None, code: str) -> None:
        name = code if stage is None else f"{stage.value[:2]}_{code}"
        blockers.setdefault(name[:64], f"{stage.value if stage else 'all stages'}: {code.replace('_', ' ')}")

    if not criteria.approved:
        block(None, "criteria_not_approved_by_owner")
    for stage in Stage:
        mine = [r for r in runs if r.stage is stage]
        if not mine:
            block(stage, "not_run")
            continue
        if len(mine) > 1:
            block(stage, "several_runs")  # All of them are judged below. Nobody may pick the best one.
        for run in mine:
            found = score(run, criteria)
            for problem in (
                *found.problems,
                *custody_problems(run, book, owner),
                *replayed.get(run.digest, ["not_replayed"]),
            ):
                block(stage, problem)
            for bad, code in (
                (run.generation != generation, "other_generation"),
                (run.binding.model != model, "other_model"),
                (_same(run.evaluator, owner), "self_evaluated"),
                (run.exposed, "exposed"),
                (run.integration is Integration.MOCK, "mock"),
                (run.evidence_class not in REAL, "evidence_class_too_weak"),
                (bool(gone & {run.digest, run.binding.data, run.binding.model, run.holdout}), "withdrawn"),
            ):
                if bad:
                    block(stage, code)
        if len(mine) == 1 and found.cases:
            metrics.append(Metric(name=f"specialist.{stage.value}", numerator=found.good, denominator=found.cases))
    mock = any(r.integration is Integration.MOCK for r in runs) or not runs
    weakest = min((r.evidence_class for r in runs), key=_strength, default=EvidenceClass.UNAVAILABLE)
    if mock and weakest in (EvidenceClass.PRODUCTION_MEASURED, EvidenceClass.REPRODUCED):
        weakest = EvidenceClass.INCONCLUSIVE
    return QualificationReceipt(
        receipt_id=receipt_id,
        subject=QualificationSubject(kind="specialist", id="specialist", digest=subject),
        owner=owner,
        evaluator=evaluator,
        suite_id=SUITE,
        suite_digest=digest([SUITE, sorted([r.stage.value, r.digest] for r in runs), sorted(blockers)]),
        outcome="not_qualified" if blockers else "qualified",
        metrics=tuple(metrics),
        blockers=tuple(FailureReason(code=code, message=text) for code, text in sorted(blockers.items()))[:64],
        limits=("A person decides about release. This receipt covers one specialist and no engineering ability.",),
        evidence_class=weakest,
        integration=Integration.MOCK if mock else Integration.INTEGRATED,
        valid_from=valid[0],
        valid_until=valid[1],
    )


def _strength(kind: EvidenceClass) -> int:
    strong = (*REAL[::-1],)
    return strong.index(kind) + 1 if kind in strong else 0
