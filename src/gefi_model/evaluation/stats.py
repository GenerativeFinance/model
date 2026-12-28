"""Exact small-sample statistics. Probabilities are rationals; bounds are rounded outward to basis points."""

from __future__ import annotations

import random
from collections.abc import Sequence
from fractions import Fraction
from math import comb

BPS = 10_000


def _upper_tail(successes: int, trials: int, p: Fraction) -> Fraction:
    """P(X >= successes)."""
    n, d = p.numerator, p.denominator
    return Fraction(
        sum(comb(trials, k) * n**k * (d - n) ** (trials - k) for k in range(successes, trials + 1)), d**trials
    )


_BITS = 160


def _tail_at_most(successes: int, trials: int, p: Fraction, limit: Fraction) -> bool:
    """Whether P(X >= successes) <= limit, exactly.

    The exact sum has thousands of terms with thousands of digits. Here each term carries a lower and an upper bound,
    rounded away from each other, so a decision is a proof. When the bounds cannot decide, the exact sum does.
    """
    up, down, whole = p.numerator, p.denominator - p.numerator, p.denominator
    if not down or not up:
        return _upper_tail(successes, trials, p) <= limit
    if 2 * limit < 1 and successes * whole <= trials * up - whole:
        return False  # below the median, where at least half of the probability lies above
    first = (comb(trials, successes) * up**successes * down ** (trials - successes)) << _BITS
    low = first // whole**trials
    high, small, large = low + 1, 0, 0
    enough = (limit.numerator << _BITS) // limit.denominator
    for k in range(successes, trials + 1):
        small, large = small + low, large + high
        if small > enough:
            return False
        more, less = (trials - k) * up, (k + 1) * down  # the next term is this one times more / less
        # The terms after this one shrink at least as fast as a geometric row, which bounds all that is left.
        if more < less and large + high * more // (less - more) + 1 <= enough:
            return True
        low, high = low * more // less, high * more // less + 1
    return _upper_tail(successes, trials, p) <= limit


def _lower_bps(successes: int, trials: int, half: Fraction) -> int:
    """The largest p, floored to 1 bp, whose upper tail is at most `half`."""
    if successes == 0:
        return 0
    lo, hi = 0, BPS
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _tail_at_most(successes, trials, Fraction(mid, BPS), half):
            lo = mid
        else:
            hi = mid - 1
    return lo


def clopper_pearson_bps(successes: int, trials: int, confidence_bps: int = 9500) -> tuple[int, int] | None:
    """Two-sided exact interval in basis points, or None when nothing was measured."""
    if trials < 0 or not 0 <= successes <= trials or not 0 < confidence_bps < BPS:
        raise ValueError("invalid counts")
    if trials == 0:
        return None
    half = Fraction(BPS - confidence_bps, 2 * BPS)
    return _lower_bps(successes, trials, half), BPS - _lower_bps(trials - successes, trials, half)


def minimum_perfect_trials(threshold_bps: int, confidence_bps: int = 9500, limit: int = 5000) -> int | None:
    """Fewest trials, all successful, whose interval lower bound reaches the threshold."""
    half = Fraction(BPS - confidence_bps, 2 * BPS)
    if threshold_bps >= BPS:
        return None  # no finite sample establishes 100%
    p, power = Fraction(threshold_bps, BPS), Fraction(1)
    for n in range(1, limit + 1):
        power *= p
        if power <= half:
            return n
    return None


def mcnemar_exact(gains: int, losses: int) -> Fraction:
    """Two-sided exact sign test on discordant pairs. No discordant pair gives 1."""
    n = gains + losses
    if min(gains, losses) < 0:
        raise ValueError("counts cannot be negative")
    tail = sum(comb(n, k) for k in range(min(gains, losses) + 1))
    return min(Fraction(1), Fraction(2 * tail, 2**n))


def holm(p_values: Sequence[Fraction], alpha: Fraction) -> list[bool]:
    """Holm step-down decisions in the input order."""
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    rejected = [False] * len(p_values)
    for step, index in enumerate(order):
        if p_values[index] > alpha / (len(p_values) - step):
            break
        rejected[index] = True
    return rejected


def cluster_bootstrap_bps(
    clusters: Sequence[Sequence[int]], seed: int, resamples: int = 2000, confidence_bps: int = 9500
) -> tuple[int, int] | None:
    """Percentile interval for the mean of per-pair differences (-1, 0, 1), resampling whole failure families.

    Tasks in one family share a cause, so treating them as independent would make the interval too narrow. With few
    clusters this is only approximate, and fewer than five return None.
    """
    groups = [list(group) for group in clusters if group]
    if len(groups) < 5:
        return None
    rng = random.Random(seed)  # noqa: S311 - reproducible resampling
    totals = [(sum(group), len(group)) for group in groups]
    means = []
    for _ in range(resamples):
        picked = [totals[rng.randrange(len(totals))] for _ in totals]
        means.append(Fraction(sum(t for t, _ in picked), sum(n for _, n in picked)))
    means.sort()
    cut = resamples * (BPS - confidence_bps) // (2 * BPS)
    low, high = means[cut] * BPS, means[resamples - 1 - cut] * BPS
    return low.numerator // low.denominator, -((-high.numerator) // high.denominator)
