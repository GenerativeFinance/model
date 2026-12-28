"""How the uncertainty of a paired comparison is resampled, as a named policy with a version.

Quarters next to each other share their errors, so whole runs of quarters are drawn. A quarter that nobody could score
is a gap in the calendar. What stands on both sides of it are not neighbours, and no block may join them.

`calendar_runs.v1`: The scored quarters fall into runs of consecutive quarters. A block is any `block_quarters` quarters
in a row inside one run. Nothing wraps around and no block is cut short. As many blocks are drawn as fit next to each
other into the runs, so a gap never makes the sample look larger. Quarters at the edge of a run are in fewer blocks, so
the draws are moved to the mean of the sample. A run that is shorter than a block could never be drawn: then there is
no interval, and so no finding.

Drawing blocks is too sure of itself when a series is short. Between two equally good methods it finds a winner far more
often than the 1 in 40 it promises (`calibration` measures this). So `separate` asks a second question of the same runs.

`contiguous_circular.v1`: The rule of before, for repeating old results. It draws by position and closes the series to
a circle. Without a gap it gives exactly the old numbers. With a gap it gives none.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import random
from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction
from math import ceil, lcm
from typing import Any

from ..canonical import EvalError, digest
from .data import quarter

Json = dict[str, Any]
Pair = tuple[int, Fraction]
"""Index of the quarter in the calendar, and the difference of the two errors."""

CALENDAR, CIRCULAR = "calendar_runs.v1", "contiguous_circular.v1"
POLICIES = (CALENDAR, CIRCULAR)
FEWEST_PAIRS, FEWEST_BLOCKS = 8, 4
MOST_RESAMPLES = 100_000


def check(spec: Json, *, horizons: int, periods: int) -> None:
    """Before a method is asked. What is wrong here would otherwise end as an empty or a meaningless interval."""
    if spec.get("unit") != "target_period":
        raise EvalError("resampling_unit_unsupported", "horizons of one target share its outcome")
    if spec.get("policy") not in POLICIES:
        raise EvalError("resampling_policy_undeclared", f"one of {', '.join(POLICIES)}")
    if type(spec.get("block_quarters")) is not int or spec["block_quarters"] < 2:
        raise EvalError("resampling_block_undeclared", "neighbouring quarters are not independent")
    if spec["block_quarters"] > periods:
        raise EvalError("resampling_block_too_long", "longer than the whole study")
    if type(spec.get("seed")) is not int:
        raise EvalError("resampling_seed_undeclared")
    # The interval is cut at 1/40 on each side, shared by the horizons. With fewer draws nothing lies beyond the cut.
    if type(spec.get("resamples")) is not int or not 40 * horizons <= spec["resamples"] <= MOST_RESAMPLES:
        raise EvalError("resampling_count", f"from {40 * horizons} to {MOST_RESAMPLES} for {horizons} horizons")
    if set(spec) != {"unit", "policy", "block_quarters", "seed", "resamples"}:
        raise EvalError("resampling_fields")


def runs(quarters: Sequence[int]) -> list[tuple[int, int]]:
    """First position and length of every run of consecutive quarters. `quarters` is in order and has none twice."""
    if any(b <= a for a, b in itertools.pairwise(quarters)):
        raise EvalError("target_period_duplicate", "or out of order")
    out: list[tuple[int, int]] = []
    for at, now in enumerate(quarters):
        if at and now == quarters[at - 1] + 1:
            out[-1] = (out[-1][0], out[-1][1] + 1)
        else:
            out.append((at, 1))
    return out


def root(value: Fraction) -> Fraction:
    wide = Context(prec=80, rounding=ROUND_HALF_EVEN)
    top, bottom = Decimal(value.numerator), Decimal(value.denominator)
    return Fraction(wide.sqrt(wide.divide(top, bottom)).quantize(Decimal("1e-12"), context=wide))


def student_t(tail: Fraction, freedom: int) -> Fraction:
    """The value that a t variable exceeds with probability `tail`, to six places and rounded up.

    The distribution has a finite sum for a whole number of degrees of freedom (Abramowitz and Stegun 26.7.3, 26.7.4).
    """
    if freedom < 1 or not 0 < tail < Fraction(1, 2):
        raise ValueError("tail or freedom")

    def beyond(t: float) -> float:
        angle = math.atan(t / math.sqrt(freedom))
        square = math.cos(angle) ** 2
        odd = freedom % 2
        term, total = 1.0, 1.0
        for k in range(1, (freedom - 1) // 2 if odd else freedom // 2):
            term *= square * ((2 * k) / (2 * k + 1) if odd else (2 * k - 1) / (2 * k))
            total += term
        if odd:
            total = 0.0 if freedom == 1 else math.sin(angle) * math.cos(angle) * total
            inside = 2 / math.pi * (angle + total)
        else:
            inside = math.sin(angle) * total
        return (1 - inside) / 2

    low, high = 0, 10**10
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if beyond(middle / 10**6) > float(tail) else (low, middle)
    return Fraction(high, 10**6)


def separate(pairs: Sequence[Pair], spec: Json, *, looks: int) -> Json:
    """The mean of the loss differences from groups of quarters next to each other, and a t interval for it.

    Each run is cut into as many groups as whole blocks fit, so a group is at least a block long and never crosses a
    gap. The means of the groups are nearly independent even where neighbours are not, and a t test on a few of them
    keeps its level for groups of unequal variance (Ibragimov and Müller 2010, t-statistic based correlation and
    heterogeneity robust inference). It is only ever a further hurdle for a claim, never the reason for one.
    """
    pairs = sorted(pairs)
    means = []
    for first, size in runs([q for q, _ in pairs]):
        count = size // spec["block_quarters"]
        for g in range(count):
            part = [v for _, v in pairs[first + g * size // count : first + (g + 1) * size // count]]
            means.append(sum(part, Fraction(0)) / len(part))
    if len(means) < FEWEST_BLOCKS:
        return {"groups": len(means), "critical": None, "interval": None}
    centre = sum(means, Fraction(0)) / len(means)
    variance = sum(((m - centre) ** 2 for m in means), Fraction(0)) / (len(means) - 1)
    critical = student_t(Fraction(1, 40) / looks, len(means) - 1)
    margin = critical * root(variance / len(means))
    return {"groups": len(means), "critical": str(critical), "interval": [str(centre - margin), str(centre + margin)]}


def interval(pairs: Sequence[Pair], spec: Json, *, looks: int) -> tuple[tuple[Fraction, Fraction] | None, Json]:
    """The interval for the mean, or none and why. What was drawn is written down in both cases."""
    pairs = sorted(pairs)
    quarters, size, length = [q for q, _ in pairs], len(pairs), spec["block_quarters"]
    found = runs(quarters)
    lengths = [n for _, n in found]
    circular = spec["policy"] == CIRCULAR
    apart = sum(n // length for n in lengths)
    starts = list(range(size)) if circular else [f + i for f, n in found for i in range(n - length + 1)]
    said: Json = {
        "policy": spec["policy"],
        "replay_only": circular,
        "block_quarters": length,
        "run_lengths": lengths,
        "eligible_blocks": len(starts),
        "blocks_per_draw": ceil(size / length) if circular else apart,
        "resamples": spec["resamples"],
        "membership_digest": None,
    }
    if size < FEWEST_PAIRS:
        return None, {**said, "why": "fewer_than_eight_targets" if size else "no_pairs"}
    if circular and len(found) > 1:
        return None, {**said, "why": "a_gap_and_a_policy_for_series_without_one"}
    if min(lengths) < length:
        return None, {**said, "why": "a_run_is_shorter_than_a_block"}
    if apart < FEWEST_BLOCKS:
        return None, {**said, "why": "fewer_than_four_separate_blocks"}

    # Whole numbers over one denominator: exact, and a draw is a sum of block sums and keeps no rows.
    scale = lcm(*(v.denominator for _, v in pairs))
    values = [int(v * scale) for _, v in pairs]
    sums = [sum(values[(s + k) % size] for k in range(length)) for s in starts]
    draws = said["blocks_per_draw"]
    tail = size - (draws - 1) * length if circular else length
    ends = [sum(values[(s + k) % size] for k in range(tail)) for s in starts] if tail < length else sums
    drawn = size if circular else draws * length

    def named(start: int) -> list[str]:
        return [quarter(quarters[(start + k) % size]) for k in range(length)]

    book = hashlib.sha256(digest({"rule": spec, "last_block": tail, "blocks": [named(s) for s in starts]}).encode())
    rng = random.Random(spec["seed"])  # noqa: S311 - reproducible resampling
    totals = []
    for _ in range(spec["resamples"]):
        picked = [rng.randrange(len(starts)) for _ in range(draws)]
        book.update(f"\n{picked}".encode())
        totals.append(sum(sums[i] for i in picked[:-1]) + ends[picked[-1]])
    totals.sort()
    # Several horizons are several chances, so each interval is wider: Bonferroni.
    cut = int(Fraction(1, 40) / looks * spec["resamples"])
    low, high = (Fraction(totals[i], drawn * scale) for i in (cut, len(totals) - 1 - cut))
    if not circular:
        centre = Fraction(sum(values), size * scale) - Fraction(sum(sums), len(sums) * length * scale)
        low, high = low + centre, high + centre
    return (low, high), {**said, "membership_digest": book.hexdigest(), "why": None}
