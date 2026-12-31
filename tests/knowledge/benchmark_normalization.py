"""Measure the synthetic calendar merge kernel, independent of receipt admission."""

import tracemalloc
from collections.abc import Iterator
from datetime import date, timedelta
from fractions import Fraction
from statistics import median, quantiles
from time import perf_counter

from gefi_model.knowledge.market_normalization import Mark, align


def marks(size: int, skip: int) -> Iterator[Mark]:
    start = date(1740, 1, 1)
    amount = Fraction(51, 101)
    for i in range(size):
        if i % skip:
            day = start + timedelta(days=i)
            close = f"{day}T16:00:00Z"
            yield Mark(day, close, amount, close)


def merge(size: int) -> tuple[int, int]:
    count = gaps = 0
    for row in align(marks(size, 17), marks(size, 23)):
        count += 1
        gaps += row.issue is not None
    return count, gaps


def main() -> None:
    for size in (10_000, 100_000):
        count, gaps = merge(size)
        samples = []
        for _ in range(10):
            start = perf_counter()
            assert merge(size) == (count, gaps)
            samples.append(perf_counter() - start)
        tracemalloc.start()
        assert merge(size) == (count, gaps)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        p50, p95 = median(samples), quantiles(samples, n=20, method="inclusive")[18]
        print(
            f"{size=} {count=} {gaps=} p50={p50 * 1000:.1f}ms p95={p95 * 1000:.1f}ms "
            f"rows_per_s={count / p50:.0f} heap_peak={peak / 1024:.1f}KiB"
        )


if __name__ == "__main__":
    main()
