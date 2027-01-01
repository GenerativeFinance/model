"""Small deterministic controls, an L2 softmax fit and a forward change-point filter."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from itertools import starmap
from operator import mul
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import Digest, Identifier, Integration, Model, inconsistent

from .features import (
    CLASSES,
    EXTENDED,
    EXTENDED_FEATURES,
    FEATURES,
    LINEAGE,
    PPM,
    FeatureRow,
    FeatureVersion,
    Regime,
    RegimeError,
)

Probability = tuple[int, int, int]
Number = Annotated[str, Field(pattern=r"^-?[0-9]+(?:\.[0-9]+)?(?:e[+-][0-9]{2,3})?$", max_length=32)]
MAX_ROWS = 30_000


@dataclass(frozen=True)
class ScoredInput:
    row: FeatureRow
    label: Regime


class Settings(Model):
    trend_ppm: Annotated[int, Field(ge=1, le=PPM)] = 650
    volatility_ppm: Annotated[int, Field(ge=1, le=PPM)] = 2100
    persistence: Annotated[int, Field(ge=1, le=8)] = 2
    minimum_support: Annotated[int, Field(ge=2, le=500)] = 8
    confidence_ppm: Annotated[int, Field(ge=333_334, le=900_000)] = 480_000
    max_z: Annotated[int, Field(ge=2, le=30)] = 7
    steps: Annotated[int, Field(ge=1, le=200)] = 50
    learning_milli: Annotated[int, Field(ge=1, le=500)] = 160
    regularization_milli: Annotated[int, Field(ge=1, le=500)] = 45


class FrozenFit(Model):
    """Numerical parameters only. Routing eligibility is absent from the model."""

    center: tuple[Number, ...]
    scale: tuple[Number, ...]
    weights: tuple[tuple[Number, ...], ...]
    temperature_milli: Literal[750, 1000, 1500, 2000]
    learn_count: int
    calibration_count: int


class Candidate(Model):
    format: Literal["gefi.model.market-regime-candidate.v1"] = "gefi.model.market-regime-candidate.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    enabled: Literal[False] = False
    method: Literal["regularized_softmax", "causal_change_filter"]
    partition: Identifier
    study_sha256: Digest
    training_sha256: Digest
    calibration_sha256: Digest
    lineage: FeatureVersion = LINEAGE
    features: tuple[Identifier, ...] = FEATURES
    training_first_slot: int
    training_last_slot: int
    settings: Settings
    parameters: FrozenFit
    seed: int
    qualifies: Literal["nothing"] = "nothing"

    @model_validator(mode="after")
    def _lineage(self) -> Self:
        expected = EXTENDED_FEATURES if self.lineage == EXTENDED else FEATURES
        if self.features != expected or len(self.parameters.center) != len(expected):
            raise inconsistent("candidate feature lineage must match its parameters")
        return self


@dataclass(frozen=True)
class Prediction:
    state: Regime | None
    probabilities: Probability | None
    reason: str | None = None


def _best(probs: tuple[float, ...]) -> int:
    return max(range(len(CLASSES)), key=probs.__getitem__)


def _quantize(probs: tuple[float, ...]) -> Probability:
    a = min(PPM, round(PPM * probs[0]))
    b = min(PPM - a, round(PPM * probs[1]))
    return a, b, PPM - a - b


def _predict(probs: tuple[float, ...], minimum: int) -> Prediction:
    label = _best(probs)
    fixed = _quantize(probs)
    accepted = probs[label] * PPM >= minimum
    return Prediction(CLASSES[label] if accepted else None, fixed, None if accepted else "weak_confidence")


def _softmax(scores: tuple[float, ...], temperature: float = 1.0) -> tuple[float, ...]:
    peak = max(scores)
    weights = tuple(math.exp((item - peak) / temperature) for item in scores)
    total = sum(weights)
    return tuple(value / total for value in weights)


class Control:
    def __init__(self, settings: Settings, persistence: bool) -> None:
        self.settings = settings
        self.persistence = persistence
        self.previous: Regime | None = None
        self.waiting: Regime | None = None
        self.count = 0
        self.last = -1

    def push(self, row: FeatureRow) -> Prediction:
        if row.slot <= self.last:
            raise RegimeError("regime_observation_order")
        if row.slot != self.last + 1:
            self.previous = self.waiting = None
            self.count = 0
        self.last = row.slot
        drift, vol = row.values[1:3]
        if drift is None or vol is None:
            self.previous = self.waiting = None
            self.count = 0
            return Prediction(None, None, row.core_status)
        state: Regime = (
            "volatile"
            if vol >= self.settings.volatility_ppm
            else "trend"
            if drift >= self.settings.trend_ppm
            else "range"
        )
        self.count = self.count + 1 if self.waiting == state else 1
        self.waiting = state
        if not self.persistence or self.previous is None or self.count >= self.settings.persistence:
            self.previous = state
        return _predict(tuple(0.7 if kind == self.previous else 0.15 for kind in CLASSES), 0)


def _scale(learn: list[ScoredInput]) -> tuple[tuple[float, ...], tuple[float, ...]]:
    center, scale = [], []
    for index in range(len(learn[0].row.values)):
        seen = [item.row.values[index] for item in learn if item.row.values[index] is not None]
        concrete = [item for item in seen if item is not None]
        mean = sum(concrete) / len(concrete) if concrete else 0.0
        std = math.sqrt(sum((value - mean) ** 2 for value in concrete) / len(concrete)) if concrete else 1.0
        center.append(mean)
        scale.append(max(std, 1.0))
    return tuple(center), tuple(scale)


def _vector(row: FeatureRow, center: tuple[float, ...], scale: tuple[float, ...]) -> tuple[float, ...]:
    z = tuple(
        0.0 if value is None else (value - mid) / size
        for value, mid, size in zip(row.values, center, scale, strict=True)
    )
    return (1.0, *z, *(float(value is None) for value in row.values))


def _scores(vector: tuple[float, ...], weights: tuple[tuple[float, ...], ...]) -> tuple[float, ...]:
    return tuple(sum(starmap(mul, zip(vector, col, strict=True))) for col in weights)


def _text(x: float) -> str:
    return format(x, ".17g")


@dataclass(frozen=True)
class Learner:
    center: tuple[float, ...]
    scale: tuple[float, ...]
    weights: tuple[tuple[float, ...], ...]
    temp: int
    settings: Settings

    def emission(self, row: FeatureRow) -> tuple[float, ...] | None:
        if len(row.values) != len(self.center):
            raise RegimeError("regime_feature_lineage_mismatch")
        if row.core_status != "ready":
            return None
        vec = _vector(row, self.center, self.scale)
        if max(map(abs, vec[1 : len(self.center) + 1])) > self.settings.max_z:
            return None
        return _softmax(_scores(vec, self.weights), self.temp / 1000)

    @classmethod
    def from_fit(cls, fit: FrozenFit, settings: Settings) -> Learner:
        width = len(fit.center)
        if (
            width not in (len(FEATURES), len(EXTENDED_FEATURES))
            or len(fit.scale) != width
            or len(fit.weights) != len(CLASSES)
            or any(len(row) != 2 * width + 1 for row in fit.weights)
        ):
            raise RegimeError("regime_parameters_invalid")
        center = tuple(map(float, fit.center))
        scale = tuple(map(float, fit.scale))
        weights = tuple(tuple(map(float, values)) for values in fit.weights)
        if (
            any(not math.isfinite(number) for number in (*center, *scale, *(v for row in weights for v in row)))
            or min(scale) <= 0
        ):
            raise RegimeError("regime_parameters_invalid")
        return cls(center, scale, weights, fit.temperature_milli, settings)

    def push(self, row: FeatureRow) -> Prediction:
        probs = self.emission(row)
        if probs is None:
            return Prediction(None, None, row.core_status if row.core_status != "ready" else "distribution_shift")
        return _predict(probs, self.settings.confidence_ppm)


class ForwardFilter:
    """Forward-only smoothing with a cumulative probability-jump reset."""

    def __init__(self, learner: Learner) -> None:
        self.learner = learner
        self.previous: tuple[float, ...] | None = None
        self.last = -1
        self.change = 0.0

    def push(self, row: FeatureRow) -> Prediction:
        if row.slot <= self.last:
            raise RegimeError("regime_observation_order")
        emission = self.learner.emission(row)
        if emission is None or row.slot != self.last + 1:
            self.previous = None
            self.change = 0.0
        self.last = row.slot
        if emission is None:
            return Prediction(None, None, row.core_status if row.core_status != "ready" else "distribution_shift")
        previous = self.previous
        if previous is not None:
            movement = sum(abs(a - b) for a, b in zip(previous, emission, strict=True))
            self.change = max(0.0, self.change + movement - 0.22)
            if self.change < 0.75:
                emission = tuple(0.60 * a + 0.40 * b for a, b in zip(previous, emission, strict=True))
            else:
                self.change = 0.0
        self.previous = emission
        return _predict(emission, self.learner.settings.confidence_ppm)


def fit(learn: list[ScoredInput], calibration: list[ScoredInput], settings: Settings) -> FrozenFit | None:
    if len(learn) + len(calibration) > MAX_ROWS:
        raise RegimeError("regime_training_limit")
    support = Counter(item.label for item in learn)
    if any(support[c] < settings.minimum_support for c in CLASSES) or not calibration:
        return None
    inputs = (*learn, *calibration)
    if any(item.row.core_status != "ready" for item in inputs):
        raise RegimeError("regime_training_feature_missing")
    if len({item.row.format for item in inputs}) != 1:
        raise RegimeError("regime_feature_lineage_mismatch")
    if max(item.row.decision_at for item in learn) >= min(item.row.decision_at for item in calibration):
        raise RegimeError("regime_calibration_overlaps_learning")
    center, scale = _scale(learn)
    calibration_vectors = [(_vector(item.row, center, scale), CLASSES.index(item.label)) for item in calibration]
    calibrated = [
        (vector, label)
        for vector, label in calibration_vectors
        if max(map(abs, vector[1 : len(center) + 1])) <= settings.max_z
    ]
    calibration_support = Counter(label for _, label in calibrated)
    if any(calibration_support[i] < settings.minimum_support for i in range(len(CLASSES))):
        return None
    examples = [(_vector(item.row, center, scale), CLASSES.index(item.label)) for item in learn]
    width = 2 * len(center) + 1
    weights = tuple(tuple(0.0 for _ in range(width)) for _ in CLASSES)
    rate = settings.learning_milli / 1000
    penalty = settings.regularization_milli / 1000
    for _ in range(settings.steps):
        grad = [[0.0] * width for _ in CLASSES]
        for features, label in examples:
            probs = _softmax(_scores(features, weights))
            for c, prob in enumerate(probs):
                delta = prob - (c == label)
                for i, value in enumerate(features):
                    grad[c][i] += delta * value
        weights = tuple(
            tuple(
                weight - rate * (g / len(examples) + (penalty * weight if i else 0.0))
                for i, (weight, g) in enumerate(zip(col, change, strict=True))
            )
            for col, change in zip(weights, grad, strict=True)
        )
    validation = [(_scores(vector, weights), label) for vector, label in calibrated]
    choices: tuple[Literal[750, 1000, 1500, 2000], ...] = (750, 1000, 1500, 2000)
    temp = min(
        choices,
        key=lambda t: sum(
            sum((p - (i == label)) ** 2 for i, p in enumerate(_softmax(scores, t / 1000)))
            for scores, label in validation
        ),
    )
    return FrozenFit(
        center=tuple(map(_text, center)),
        scale=tuple(map(_text, scale)),
        weights=tuple(tuple(map(_text, values)) for values in weights),
        temperature_milli=temp,
        learn_count=len(learn),
        calibration_count=len(calibrated),
    )
