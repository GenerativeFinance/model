"""Metrics for descriptive states; abstentions, missing support and transitions are explicit."""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from .candidates import Prediction
from .features import CLASSES, PPM, Regime


@dataclass(frozen=True)
class Case:
    fold: str
    market: str
    asset: str
    venue: str
    slot: int
    truth: Regime | None


def _ppm(n: int, d: int) -> int | None:
    return round(PPM * n / d) if d else None


def _runs(cases: list[Case]) -> list[list[int]]:
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, item in enumerate(cases):
        if item.truth is not None:
            groups[item.fold, item.market].append(i)
    output = []
    for group in groups.values():
        run: list[int] = []
        for i in sorted(group, key=lambda j: cases[j].slot):
            if run and cases[run[-1]].slot + 1 != cases[i].slot:
                output.append(run)
                run = []
            run.append(i)
        output.append(run)
    return output


def _brier(truth: Regime, probabilities: tuple[int, ...]) -> int:
    return sum((p - (PPM if truth == label else 0)) ** 2 for label, p in zip(CLASSES, probabilities, strict=True))


def metrics(cases: list[Case], guesses: list[Prediction], *, research: bool = False) -> dict[str, Any]:
    support = {label: sum(c.truth == label for c in cases) for label in CLASSES}
    hits = {label: sum(c.truth == p.state == label for c, p in zip(cases, guesses, strict=True)) for label in CLASSES}
    recall = {label: _ppm(hits[label], support[label]) for label in CLASSES}
    balanced = (
        round(sum(value for value in recall.values() if value is not None) / len(CLASSES))
        if all(support.values())
        else None
    )
    brier = 0
    covered = 0
    scored = 0
    bins = [[0, 0, 0] for _ in range(10)]
    for case, guess in zip(cases, guesses, strict=True):
        if guess.state is None or guess.probabilities is None:
            continue
        covered += 1
        if case.truth is None:
            continue
        scored += 1
        brier += _brier(case.truth, guess.probabilities)
        confidence = max(guess.probabilities)
        bucket = bins[min(confidence // 100_000, 9)]
        bucket[0] += 1
        bucket[1] += confidence
        bucket[2] += PPM if guess.state == case.truth else 0

    false_transitions = transition_pairs = truth_changes = missed = 0
    delays = []
    for run in _runs(cases):
        pending: tuple[int, Regime] | None = None
        for before, after in pairwise(run):
            old, new = cases[before], cases[after]
            past, current = guesses[before].state, guesses[after].state
            if past is not None and current is not None:
                transition_pairs += 1
                false_transitions += old.truth == new.truth and past != current
            if new.truth is not None and old.truth != new.truth:
                missed += pending is not None
                truth_changes += 1
                pending = new.slot, new.truth
            if pending is not None and pending[1] == current:
                delays.append(new.slot - pending[0])
                pending = None
        missed += pending is not None
    report = {
        "eligible": len(cases),
        "covered": covered,
        "coverage_ppm": _ppm(covered, len(cases)),
        "trusted_labels": sum(support.values()),
        "weak_labels": len(cases) - sum(support.values()),
        "scored_probabilities": scored,
        "abstentions": dict(sorted(Counter(p.reason for p in guesses if p.reason is not None).items())),
        "support": support,
        "per_class_recall_ppm": recall,
        "balanced_accuracy_ppm": balanced,
        "brier_ppm": round(brier / (PPM * scored)) if scored else None,
        "calibration_error_ppm": round(sum(abs(pred - true) for _, pred, true in bins) / scored) if scored else None,
        "false_transitions": false_transitions,
        "covered_transition_pairs": transition_pairs,
        "true_transitions": truth_changes,
        "missed_transitions": missed,
        "detection_delay_bars": sorted(delays),
    }

    if research:
        predicted = Counter(p.state for c, p in zip(cases, guesses, strict=True) if c.truth is not None)
        f1 = {
            label: _ppm(2 * hits[label], support[label] + predicted[label]) if support[label] else None
            for label in CLASSES
        }
        report.update(
            macro_f1_ppm=round(sum(x for x in f1.values() if x is not None) / len(CLASSES))
            if all(support.values())
            else None,
            per_class_f1_ppm=f1,
            trusted_coverage_ppm=_ppm(scored, sum(support.values())),
        )
    return report


def paired(
    cases: list[Case],
    candidate: list[Prediction],
    control: list[Prediction],
    seed: int,
) -> dict[str, Any]:
    """Synthetic descriptive 95% block interval for paired correctness, including abstentions."""
    deltas = [
        0 if row.truth is None else (a.state == row.truth) - (b.state == row.truth)
        for row, a, b in zip(cases, candidate, control, strict=True)
    ]
    common_brier = [
        _brier(row.truth, b.probabilities) - _brier(row.truth, a.probabilities)
        for row, a, b in zip(cases, candidate, control, strict=True)
        if row.truth is not None
        and a.state is not None
        and b.state is not None
        and a.probabilities is not None
        and b.probabilities is not None
    ]
    blocks = [
        sum(deltas[i] for i in run[first : first + 4]) for run in _runs(cases) for first in range(0, len(run) - 3, 4)
    ]
    limits = None
    if len(blocks) >= 4:
        rng = random.Random(seed)  # noqa: S311 - fixed benchmark resampling
        sampled = sorted(sum(rng.choices(blocks, k=len(blocks))) for _ in range(400))
        limits = [_ppm(sampled[10], 4 * len(blocks)), _ppm(sampled[389], 4 * len(blocks))]
    return {
        "paired": sum(row.truth is not None for row in cases),
        "pairs_in_blocks": 4 * len(blocks),
        "correctness_delta_ppm": _ppm(sum(deltas), sum(row.truth is not None for row in cases)),
        "interval_ppm": limits,
        "common_probability_pairs": len(common_brier),
        "common_brier_gain_ppm": round(sum(common_brier) / (PPM * len(common_brier))) if common_brier else None,
    }
