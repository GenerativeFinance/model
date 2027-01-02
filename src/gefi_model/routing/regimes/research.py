"""Disabled cross-market research candidates with a price-only support check."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .candidates import (
    Learner,
    Prediction,
    ScoredInput,
    Settings,
    _predict,
    _scale,
    _softmax,
    fit,
)
from .features import CLASSES, FEATURES, PPM, FeatureRow

PRICE_FEATURES = FEATURES[:4]
TREE_DEPTHS = (1, 2, 3)
TEMPERATURES = (750, 1000, 1500, 2000)
PriceVector = tuple[int, ...]


def price_row(row: FeatureRow) -> FeatureRow:
    width = len(PRICE_FEATURES)
    return row.model_copy(update={"values": (*row.values[:width], *(None,) * (len(row.values) - width))})


def shift_features(row: FeatureRow, learner: Learner) -> tuple[int, ...]:
    return tuple(
        i
        for i, (value, mid, std) in enumerate(zip(row.values, learner.center, learner.scale, strict=True))
        if value is not None and abs((value - mid) / std) > learner.settings.max_z
    )


def price_candidates(
    learn: list[ScoredInput], cal: list[ScoredInput], settings: Settings
) -> tuple[Learner | None, dict[str, Any]]:
    params = fit(
        [ScoredInput(price_row(item.row), item.label) for item in learn],
        [ScoredInput(price_row(item.row), item.label) for item in cal],
        settings,
    )
    return (
        (Learner.from_fit(params, settings) if params is not None else None),
        {"features": list(PRICE_FEATURES), "parameters": params.to_wire() if params is not None else None},
    )


def _price_values(row: FeatureRow) -> PriceVector | None:
    values = tuple(value for value in row.values[: len(PRICE_FEATURES)] if value is not None)
    return values if row.core_status == "ready" and len(values) == len(PRICE_FEATURES) else None


@dataclass(frozen=True)
class Tree:
    counts: tuple[int, ...]
    split: tuple[int, int, Tree, Tree] | None = None

    def wire(self) -> dict[str, Any]:
        node: dict[str, Any] = {"training_counts": list(self.counts)}
        if self.split is not None:
            feature, threshold, left, right = self.split
            node.update(feature=PRICE_FEATURES[feature], threshold_ppm=threshold, left=left.wire(), right=right.wire())
        return node

    def log_probabilities(self, values: PriceVector) -> tuple[float, ...]:
        node = self
        while node.split is not None:
            feature, threshold, left, right = node.split
            node = left if values[feature] <= threshold else right
        # The common normalization cancels in softmax.
        return tuple(math.log(count + 1) for count in node.counts)


TreeSamples = list[tuple[PriceVector, int]]


def _counts(items: TreeSamples) -> tuple[int, ...]:
    support = Counter(label for _, label in items)
    return tuple(support[i] for i in range(len(CLASSES)))


def _impurity(counts: tuple[int, ...]) -> float:
    return sum(counts) - sum(n * n for n in counts) / sum(counts)


def _tree(items: TreeSamples, depth: int, minimum: int) -> Tree:
    counts = _counts(items)
    best = None
    loss = _impurity(counts)
    if depth and len(items) >= 2 * minimum and loss:
        for index in range(len(PRICE_FEATURES)):
            ordered = sorted(items, key=lambda item: item[0][index])
            # Compare at most 15 training quantiles per feature. Never split equal values.
            thresholds = {ordered[len(ordered) * q // 16][0][index] for q in range(1, 16)}
            for threshold in sorted(thresholds):
                left = [item for item in ordered if item[0][index] <= threshold]
                if not minimum <= len(left) <= len(items) - minimum:
                    continue
                right = ordered[len(left) :]
                score = _impurity(_counts(left)) + _impurity(_counts(right))
                if score < loss:
                    best, loss = (index, threshold, left, right), score
    if best is None:
        return Tree(counts)
    index, threshold, left, right = best
    return Tree(counts, (index, threshold, _tree(left, depth - 1, minimum), _tree(right, depth - 1, minimum)))


def _in_support(values: PriceVector, center: tuple[float, ...], scale: tuple[float, ...], max_z: int) -> bool:
    return all(abs((value - center[i]) / scale[i]) <= max_z for i, value in enumerate(values))


@dataclass(frozen=True)
class TreeScorer:
    tree: Tree
    temperature_milli: int
    center: tuple[float, ...]
    scale: tuple[float, ...]
    settings: Settings

    def push(self, row: FeatureRow) -> Prediction:
        values = _price_values(row)
        if values is None:
            reason = "missing_price_feature" if row.core_status == "ready" else row.core_status
            return Prediction(None, None, reason)
        if not _in_support(values, self.center, self.scale, self.settings.max_z):
            return Prediction(None, None, "distribution_shift")
        probabilities = _softmax(self.tree.log_probabilities(values), self.temperature_milli / 1000)
        return _predict(probabilities, self.settings.confidence_ppm)


def fit_tree(
    learn: list[ScoredInput], cal: list[ScoredInput], settings: Settings
) -> tuple[TreeScorer | None, dict[str, Any]]:
    training = [
        (values, CLASSES.index(item.label)) for item in learn if (values := _price_values(item.row)) is not None
    ]
    minimum = settings.minimum_support
    report: dict[str, Any] = {"features": list(PRICE_FEATURES), "trials": [], "selected": None}
    if min(_counts(training)) < minimum:
        return None, report | {"reason": "insufficient_training_support"}
    if max(item.row.decision_at for item in learn) >= min((item.row.decision_at for item in cal), default=0):
        return None, report | {"reason": "missing_or_overlapping_validation"}
    sd_center, sd_scale = _scale(learn)
    center, scale = sd_center[: len(PRICE_FEATURES)], sd_scale[: len(PRICE_FEATURES)]
    validation = [
        (values, CLASSES.index(item.label))
        for item in cal
        if (values := _price_values(item.row)) is not None and _in_support(values, center, scale, settings.max_z)
    ]
    if min(_counts(validation)) < minimum:
        return None, report | {"reason": "insufficient_validation_support"}
    trials = []
    ranked: list[tuple[tuple[int, int, int, int], Tree, dict[str, int]]] = []
    for depth in TREE_DEPTHS:
        root = _tree(training, depth, minimum)
        predictions = [(root.log_probabilities(values), label) for values, label in validation]
        for temperature in TEMPERATURES:
            loss = sum(
                sum((p - (i == label)) ** 2 for i, p in enumerate(_softmax(scores, temperature / 1000)))
                for scores, label in predictions
            )
            ppm = round(loss * PPM / len(validation))
            trial = {"depth": depth, "temperature_milli": temperature, "validation_brier_ppm": ppm}
            trials.append(trial)
            ranked.append(((ppm, depth, abs(temperature - 1000), temperature), root, trial))
    _, tree, selected = min(ranked, key=lambda item: item[0])
    scorer = TreeScorer(tree, selected["temperature_milli"], center, scale, settings)
    return scorer, report | {
        "trials": trials,
        "selected": selected,
        "tree": tree.wire(),
        "center": [format(x, ".17g") for x in center],
        "scale": [format(x, ".17g") for x in scale],
        "validation_count": len(validation),
    }
