"""Predeclared descriptive regime comparisons, without an activation path."""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Annotated, Any, Literal, Self

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Digest, Identifier, Integration, Model, inconsistent, require_unique

from .candidates import (
    Candidate,
    Control,
    ForwardFilter,
    Learner,
    Prediction,
    ScoredInput,
    Settings,
    _predict,
    fit,
)
from .features import (
    CLASSES,
    EXTENDED_FEATURES,
    FEATURES,
    FeaturePlan,
    FeatureRow,
    Market,
    Point,
    Regime,
    RegimeError,
    Time,
    Trailing,
)
from .metrics import Case, metrics, paired
from .research import PRICE_FEATURES, TreeScorer, fit_tree, price_candidates, price_row, shift_features

ARMS = ("threshold", "persistence", "pooled", "filtered", "local", "permuted_labels", "constant")
RESEARCH_ARMS = ("price_pooled", "price_filtered", "price_tree")
Score = Callable[[FeatureRow], Prediction]


class Label(Model):
    slot: Annotated[int, Field(ge=0, le=10**8)]
    state: Regime
    available_at: Time
    source_sha256: Digest
    weak: Literal[True] | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        wire: dict[str, Any] = handler(self)
        if self.weak is None:
            wire.pop("weak", None)
        return wire


@dataclass(frozen=True)
class Tape:
    market: Market
    points: tuple[Point, ...]
    labels: tuple[Label, ...]


class Fold(Model):
    id: Identifier
    learn_start: int
    calibration_start: int
    test_start: int
    test_stop: int
    held_time: bool = False

    @model_validator(mode="after")
    def _time(self) -> Self:
        if not 0 <= self.learn_start < self.calibration_start < self.test_start < self.test_stop:
            raise inconsistent("learning, calibration and evaluation windows must be ordered")
        return self


class TransferPlan(Model):
    embargo_slots: Annotated[int, Field(ge=4, le=128)]
    held_asset: Literal["equity", "fx", "commodity", "rate"] | None = None
    stress_start: int | None = None


class Study(Model):
    format: Literal["gefi.model.regime-study.v1"] = "gefi.model.regime-study.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    features: FeaturePlan
    settings: Settings
    folds: Annotated[tuple[Fold, ...], Field(min_length=2, max_length=8)]
    held_market: Identifier
    held_venue: Identifier
    dataset_sha256: Digest
    seed: Annotated[int, Field(ge=0, le=2**31 - 1)]

    research: TransferPlan | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        wire: dict[str, Any] = handler(self)
        if self.research is None:
            wire.pop("research", None)
        return wire

    @model_validator(mode="after")
    def _split(self) -> Self:
        require_unique((f.id for f in self.folds), "fold")
        if (
            not self.folds[-1].held_time
            or any(f.held_time for f in self.folds[:-1])
            or any(a.test_stop != b.test_start for a, b in pairwise(self.folds))
        ):
            raise inconsistent("chronological complete test windows must end with a held-out period")
        research = self.research
        if research is not None:
            gap = research.embargo_slots
            if gap < self.features.window or any(
                gap >= min(f.calibration_start - f.learn_start, f.test_start - f.calibration_start) for f in self.folds
            ):
                raise inconsistent("embargo must separate trailing inputs and leave nonempty fitting windows")
            if research.stress_start is not None and not (
                self.folds[-1].test_start < research.stress_start < self.folds[-1].test_stop
            ):
                raise inconsistent("stress boundary must lie within the final evaluation window")
        return self

    def holds(self, market: Market) -> bool:
        return (
            market.id == self.held_market
            or market.venue == self.held_venue
            or (self.research is not None and market.asset == self.research.held_asset)
        )


def dataset_identity(tapes: Sequence[Tape]) -> str:
    return digest(
        [
            [
                tape.market.to_wire(),
                digest([point.to_wire() for point in tape.points]),
                digest([label.to_wire() for label in tape.labels]),
            ]
            for tape in sorted(tapes, key=lambda item: item.market.id)
        ]
    )


def history(tape: Tape, plan: FeaturePlan) -> dict[int, FeatureRow]:
    engine = Trailing(tape.market, plan)
    return {point.slot: engine.push(point) for point in tape.points}


def _sample(
    tape: Tape,
    rows: dict[int, FeatureRow],
    start: int,
    end: int,
    delay: int,
) -> list[ScoredInput]:
    cutoff = tape.market.close_at(end - 1) + delay
    return [
        ScoredInput(rows[label.slot], label.state)
        for label in tape.labels
        if start <= label.slot < end
        and label.available_at <= cutoff
        and not label.weak
        and label.slot in rows
        and rows[label.slot].core_status == "ready"
    ]


def _fit_samples(
    study: Study, fold: Fold, data: Sequence[Tape], observed: dict[str, dict[int, FeatureRow]]
) -> dict[str, tuple[list[ScoredInput], list[ScoredInput]]]:
    gap = study.research.embargo_slots if study.research is not None else 0
    delay = study.features.decision_delay_seconds
    return {
        tape.market.id: (
            _sample(tape, observed[tape.market.id], fold.learn_start, fold.calibration_start - gap, delay),
            _sample(tape, observed[tape.market.id], fold.calibration_start, fold.test_start - gap, delay),
        )
        for tape in data
        if not study.holds(tape.market)
    }


def _identity(rows: list[ScoredInput]) -> str:
    return digest([[x.row.market, x.row.slot, x.row.input_sha256, x.label] for x in rows])


def _abstain(_: FeatureRow, *, reason: str = "no_training_support") -> Prediction:
    return Prediction(None, None, reason)


@dataclass
class Work:
    cases: list[Case]
    guesses: dict[str, list[Prediction]]
    artifacts: list[Candidate]
    fold_reports: list[dict[str, Any]]
    shifts: list[tuple[int, ...]]
    trials: list[dict[str, Any]]


def _learn(
    study: Study,
    fold: Fold,
    learn: list[ScoredInput],
    cal: list[ScoredInput],
) -> tuple[dict[str, Score], list[Candidate], Learner | None]:
    params = fit(learn, cal, study.settings)
    artifacts = []
    pooled: Score
    if params is None:
        learner = None
        pooled = _abstain
    else:
        learner = Learner.from_fit(params, study.settings)
        pooled = learner.push
        for method in ("regularized_softmax", "causal_change_filter"):
            artifacts.append(
                Candidate(
                    method=method,
                    partition=fold.id,
                    study_sha256=digest(study.to_wire()),
                    training_sha256=_identity(learn),
                    calibration_sha256=_identity(cal),
                    training_first_slot=min(row.row.slot for row in learn),
                    training_last_slot=max(row.row.slot for row in learn),
                    lineage=study.features.lineage,
                    features=EXTENDED_FEATURES if study.features.extended else FEATURES,
                    settings=study.settings,
                    parameters=params,
                    seed=study.seed,
                )
            )
    labels = [item.label for item in learn]
    random.Random(study.seed).shuffle(labels)  # noqa: S311 - deterministic negative control
    permuted = fit(
        [ScoredInput(item.row, label) for item, label in zip(learn, labels, strict=True)], cal, study.settings
    )
    shuffled = Learner.from_fit(permuted, study.settings).push if permuted is not None else _abstain
    frequencies = tuple(sum(item.label == kind for item in learn) / len(learn) for kind in CLASSES) if learn else ()

    def prior(row: FeatureRow) -> Prediction:
        if row.core_status != "ready" or not frequencies:
            return _abstain(row, reason=row.core_status if row.core_status != "ready" else "no_training_support")
        return _predict(frequencies, study.settings.confidence_ppm)

    return (
        {
            "pooled": pooled,
            "permuted_labels": shuffled,
            "constant": prior,
        },
        artifacts,
        learner,
    )


def _validated(study: Study, data: Sequence[Tape]) -> list[Tape]:
    if len(data) < 3 or len(data) > 16 or sum(len(item.points) + len(item.labels) for item in data) > 100_000:
        raise RegimeError("regime_study_budget")
    ordered = sorted(data, key=lambda item: item.market.id)
    clocks = {(item.market.epoch, item.market.cadence_seconds) for item in ordered}
    if (
        len({x.market.id for x in ordered}) != len(ordered)
        or len(clocks) != 1
        or study.held_market not in {x.market.id for x in ordered}
        or study.held_venue not in {x.market.venue for x in ordered if x.market.id != study.held_market}
        or not any(not study.holds(x.market) for x in ordered)
        or (
            study.research is not None
            and study.research.held_asset is not None
            and study.research.held_asset not in {x.market.asset for x in ordered}
        )
        or dataset_identity(data) != study.dataset_sha256
    ):
        raise RegimeError("regime_study_identity_mismatch")
    for tape in ordered:
        if len({label.slot for label in tape.labels}) != len(tape.labels) or any(
            label.available_at < tape.market.close_at(label.slot) for label in tape.labels
        ):
            raise RegimeError("regime_label_scope_invalid")
    return ordered


def _grouped(work: Work, study: Study) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, row in enumerate(work.cases):
        for kind, name in (
            ("fold", row.fold),
            ("market", row.market),
            ("venue", row.venue),
            ("asset", row.asset),
        ):
            groups[kind, name].append(i)
        if row.truth is not None:
            groups["regime", row.truth].append(i)
        if row.fold == study.folds[-1].id:
            groups["held_asset", row.asset].append(i)
            if study.research is not None and study.research.stress_start is not None:
                phase = "pre_stress" if row.slot < study.research.stress_start else "stress"
                groups[phase, row.market].append(i)
            if row.truth is not None:
                groups["held_regime", row.truth].append(i)
    groups["all", "all"] = list(range(len(work.cases)))
    result = []
    for (group, value), ids in sorted(groups.items()):
        selected = [work.cases[i] for i in ids]
        baseline = [work.guesses["threshold"][i] for i in ids]
        arms = {}
        for arm in work.guesses:
            guesses = [work.guesses[arm][i] for i in ids]
            report = metrics(selected, guesses, research=study.research is not None)
            if arm != "threshold":
                report["paired_vs_threshold"] = paired(selected, guesses, baseline, study.seed)
            if study.research is not None and arm in RESEARCH_ARMS:
                report["paired_vs_pooled"] = paired(
                    selected, guesses, [work.guesses["pooled"][i] for i in ids], study.seed
                )
            arms[arm] = report
        item = {"group": group, "value": value, "arms": arms}
        if study.research is not None:
            features = EXTENDED_FEATURES if study.features.extended else FEATURES
            reasons: Counter[str] = Counter()
            offenders: Counter[str] = Counter()
            for i in ids:
                shifts = work.shifts[i]
                if shifts:
                    core = any(j < len(PRICE_FEATURES) for j in shifts)
                    auxiliary = any(j >= len(PRICE_FEATURES) for j in shifts)
                    reasons["joint" if core and auxiliary else "price_only" if core else "auxiliary_only"] += 1
                    offenders.update(features[j] for j in shifts)
            item["pooled_distribution_shift"] = {"by_scope": dict(reasons), "by_feature": dict(offenders)}
        result.append(item)
    return result


def _transfer(study: Study, tapes: Sequence[Tape], groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    held = [("market", tape.market.id) for tape in tapes if study.holds(tape.market)]
    if study.research is not None and study.research.stress_start is not None:
        held.extend(("stress", tape.market.id) for tape in tapes if study.holds(tape.market))
    held.append(("venue", study.held_venue))
    if study.research is not None and study.research.held_asset is not None:
        held.append(("held_asset", study.research.held_asset))
    indexed = {(row["group"], row["value"]): row["arms"] for row in groups}
    checks = []
    candidates = ("pooled", "filtered", *RESEARCH_ARMS) if study.research is not None else ("pooled", "filtered")
    for arm in candidates:
        evidence = []
        for kind, name in held:
            cohort = indexed[kind, name]
            candidate, control = cohort[arm], cohort["threshold"]
            paired_evidence = candidate["paired_vs_threshold"]
            interval = paired_evidence["interval_ppm"]
            common = paired_evidence["common_probability_pairs"] >= study.settings.minimum_support
            losses = []
            if candidate["coverage_ppm"] < control["coverage_ppm"]:
                losses.append("coverage")
            if common and paired_evidence["common_brier_gain_ppm"] < 0:
                losses.append("common_brier")
            for label in CLASSES:
                if (
                    candidate["support"][label] >= study.settings.minimum_support
                    and candidate["per_class_recall_ppm"][label] < control["per_class_recall_ppm"][label]
                ):
                    losses.append(f"recall_{label}")
            enough = (
                common and min(candidate["support"].values()) >= study.settings.minimum_support and interval is not None
            )
            status = (
                "regression"
                if losses
                else "insufficient_support"
                if not enough
                else "inconclusive"
                if interval[0] <= 0
                else "synthetic_check_passed"
            )
            evidence.append({
                "group": kind, "value": name, "status": status, "regressions": losses,
                "coverage_delta_ppm": candidate["coverage_ppm"] - control["coverage_ppm"],
                "common_probability_pairs": paired_evidence["common_probability_pairs"],
                "common_brier_gain_ppm": paired_evidence["common_brier_gain_ppm"],
                "paired_interval_ppm": interval,
            })  # fmt: skip
        checks.append(
            {
                "arm": arm,
                "decision": "retain_control"
                if any(row["status"] != "synthetic_check_passed" for row in evidence)
                else "synthetic_evidence_only",
                "holdouts": evidence,
            }
        )
    return checks


def _research_scores(price: Learner | None, tree: TreeScorer | None) -> dict[str, Score]:
    if price is None:
        return {"price_pooled": _abstain, "price_filtered": _abstain, "price_tree": tree.push if tree else _abstain}
    filtered = ForwardFilter(price)
    return {
        "price_pooled": lambda row: price.push(price_row(row)),
        "price_filtered": lambda row: filtered.push(price_row(row)),
        "price_tree": tree.push if tree is not None else _abstain,
    }


def evaluate(study: Study, tapes: Sequence[Tape]) -> dict[str, Any]:
    data = _validated(study, tapes)
    observed = {t.market.id: history(t, study.features) for t in data}
    research = study.research
    arms = (*ARMS, *RESEARCH_ARMS) if research is not None else ARMS
    work = Work([], {arm: [] for arm in arms}, [], [], [], [])
    gap = research.embargo_slots if research is not None else 0
    for fold in study.folds:
        pools = _fit_samples(study, fold, data, observed)
        learn = [row for first, _ in pools.values() for row in first]
        cal = [row for _, second in pools.values() for row in second]
        scores, artifacts, learner = _learn(study, fold, learn, cal)
        work.artifacts.extend(artifacts)
        price, tree = None, None
        if research is not None:
            price, price_trial = price_candidates(learn, cal, study.settings)
            tree, tree_trial = fit_tree(learn, cal, study.settings)
            receipt = {
                "fold": fold.to_wire(),
                "training_markets": list(pools),
                "training_sha256": _identity(learn),
                "validation_sha256": _identity(cal),
                "training_stop_exclusive": fold.calibration_start - gap,
                "validation_stop_exclusive": fold.test_start - gap,
                "settings": study.settings.to_wire(),
                "lineage": study.features.lineage,
                "price_softmax": price_trial,
                "price_tree": tree_trial,
            }
            work.trials.append({**receipt, "artifact_sha256": digest(receipt)})
        before = len(work.cases)
        for tape in data:
            market = tape.market
            held = study.holds(market)
            if held and not fold.held_time:
                continue
            rows = observed[market.id]
            local = None if held else fit(*pools[market.id], study.settings)
            actions = {
                **scores,
                "threshold": Control(study.settings, False).push,
                "persistence": Control(study.settings, True).push,
            }
            actions["filtered"] = ForwardFilter(learner).push if learner is not None else _abstain
            actions["local"] = Learner.from_fit(local, study.settings).push if local is not None else _abstain
            if research is not None:
                actions.update(_research_scores(price, tree))
            selected = sorted(
                (label for label in tape.labels if fold.test_start <= label.slot < fold.test_stop),
                key=lambda label: label.slot,
            )
            if len(selected) != fold.test_stop - fold.test_start:
                raise RegimeError("regime_labels_missing")
            for label in selected:
                work.cases.append(
                    Case(
                        fold.id, market.id, market.asset, market.venue, label.slot, None if label.weak else label.state
                    )
                )
                row = rows.get(label.slot)
                if research is not None:
                    work.shifts.append(shift_features(row, learner) if row is not None and learner is not None else ())
                for arm, action in actions.items():
                    work.guesses[arm].append(action(row) if row is not None else Prediction(None, None, "missing"))
        work.fold_reports.append(
            {
                "fold": fold.id,
                "training_sha256": _identity(learn),
                "calibration_sha256": _identity(cal),
                "fit_supported": bool(artifacts),
                "learn": len(learn),
                "calibration": len(cal),
                "tested": len(work.cases) - before,
            }
        )
    digest_predictions = digest(
        [
            [
                [case.fold, case.market, case.slot],
                [
                    [
                        work.guesses[arm][i].state,
                        list(work.guesses[arm][i].probabilities or ()),
                        work.guesses[arm][i].reason,
                    ]
                    for arm in arms
                ],
            ]
            for i, case in enumerate(work.cases)
        ]
    )
    groups = _grouped(work, study)
    report: dict[str, Any] = {
        "format": "gefi.model.regime-study-report.v2" if research is not None else "gefi.model.regime-study-report.v1",
        "integration": "mock",
        "qualifies": "nothing",
        "study_sha256": digest(study.to_wire()),
        "dataset_sha256": study.dataset_sha256,
        "label_sources": sorted({x.source_sha256 for tape in data for x in tape.labels}),
        "predictions_sha256": digest_predictions,
        "folds": work.fold_reports,
        "groups": groups,
        "transfer_assessment": _transfer(study, data, groups),
        "candidates": [artifact.to_wire() for artifact in work.artifacts],
        "portfolio": {
            "status": "unavailable",
            "approach": "small_classifier",
            "reason": "routing_case_evidence_required",
            "record": None,
        },
        "disposition": "keep_control_candidate_disabled",
    }

    if research is not None:
        report["research_receipt"] = {
            "format": "gefi.model.regime-research-receipt.v1",
            "enabled": False,
            "registry_status": "unavailable",
            "registry_blockers": ["synthetic_labels", "approved_dataset_required", "independent_review_required"],
            "dataset_sha256": study.dataset_sha256,
            "study_sha256": report["study_sha256"],
            "predictions_sha256": digest_predictions,
            "label_sources": report["label_sources"],
            "trials": work.trials,
        }
    return report
