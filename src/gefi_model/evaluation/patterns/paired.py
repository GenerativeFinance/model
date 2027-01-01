"""Moving-block paired uncertainty over comparable market opportunities."""

from __future__ import annotations

import random
from fractions import Fraction
from typing import TypedDict

from gefi_model.evaluation.canonical import EvalError, frac
from gefi_model.evaluation.forecast.resampling import FEWEST_BLOCKS, FEWEST_PAIRS, runs
from gefi_model.evaluation.patterns.study_spec import Plan, keyed_hash


class Uncertainty(TypedDict):
    interval_ppm: list[str] | None
    paired: int
    run_lengths: list[int]
    represented: int
    calendar_exclusions: int
    eligible_blocks: int
    blocks_per_draw: int
    paired_mean_ppm: str | None
    reason: str | None
    membership_sha256: str | None


def interval(pairs: list[tuple[int, int]], plan: Plan, *, looks: int | None = None) -> Uncertainty:
    """Do not wrap or cross gaps. Disclose exactly which observations support the interval."""
    comparisons = plan.looks if looks is None else looks
    if not 0 < comparisons <= plan.resamples // 40:
        raise EvalError("pattern_resampling_multiplicity")
    contiguous = runs([slot for slot, _ in pairs])
    eligible = [(first, n) for first, n in contiguous if n >= plan.block_size]
    represented = sum(n for _, n in eligible)
    draws = sum(n // plan.block_size for _, n in eligible)
    blocks = [
        sum(pairs[j][1] for j in range(i, i + plan.block_size))
        for first, n in eligible
        for i in range(first, first + n - plan.block_size + 1)
    ]
    used = sum(pairs[j][1] for first, n in eligible for j in range(first, first + n))
    result = Uncertainty(
        interval_ppm=None,
        paired=len(pairs),
        run_lengths=[n for _, n in contiguous],
        represented=represented,
        calendar_exclusions=len(pairs) - represented,
        eligible_blocks=len(blocks),
        blocks_per_draw=draws,
        paired_mean_ppm=frac(Fraction(used, represented)) if represented else None,
        reason="insufficient_contiguous_pairs",
        membership_sha256=None,
    )
    if represented < FEWEST_PAIRS or draws < FEWEST_BLOCKS:
        return result

    rng = random.Random(plan.seed)  # noqa: S311 - reproducible resampling
    denominator = draws * plan.block_size
    samples = sorted(sum(rng.choices(blocks, k=draws)) for _ in range(plan.resamples))
    # Recenter for unequal block membership at the edges of a run.
    offset = Fraction(used, represented) - Fraction(sum(blocks), len(blocks) * plan.block_size)
    # Convert the conservative one-based tail rank into a zero-based list index.
    tail = (plan.resamples + 1) // (40 * comparisons) - 1
    result["interval_ppm"] = [
        frac(Fraction(samples[tail], denominator) + offset),
        frac(Fraction(samples[-tail - 1], denominator) + offset),
    ]
    result["reason"] = None
    result["membership_sha256"] = keyed_hash(
        [
            {"length": plan.block_size, "seed": plan.seed, "resamples": plan.resamples, "looks": comparisons},
            [[pairs[first][0], n] for first, n in eligible],
        ]
    )
    return result
