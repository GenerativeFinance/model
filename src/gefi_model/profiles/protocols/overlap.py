"""Whether sums over overlapping groups would show the sum over a small group.

Two totals that differ by one person show that person's part. More totals can be combined, so this looks at all linear
combinations through the reduced row echelon form. A finding is certain up to the size of the prime. No finding means
that no single class of people is exposed and that no two sets differ by too few. It is no proof for every combination,
and it assumes that a person's part is the same in each round, which is the bad case.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

PRIME = 2**61 - 1
MOST_WORK = 5_000_000
Group = Mapping[str, str]
"""One round: participant to institution."""


def exposes_few(rounds: Sequence[Group], people: int, institutions: int) -> bool | None:
    """True when a group below one of the two limits is exposed. None when there is too much to compare."""
    sets = list({frozenset(item.items()): item for item in rounds}.values())
    patterns: dict[int, list[tuple[str, str]]] = {}
    seen: dict[tuple[str, str], int] = {}
    for number, group in enumerate(sets):
        for member in group.items():
            seen[member] = seen.get(member, 0) | 1 << number
    for member, pattern in seen.items():
        patterns.setdefault(pattern, []).append(member)
    if len(sets) ** 2 * len(patterns) > MOST_WORK:
        return None
    classes = [patterns[pattern] for pattern in sorted(patterns)]
    rows = [[pattern >> number & 1 for pattern in sorted(patterns)] for number in range(len(sets))]

    def few(which: Collection[int]) -> bool:
        members = [member for index in which for member in classes[index]]
        return len(members) < people or len({owner for _, owner in members}) < institutions

    for first in range(len(rows)):
        for second in range(first):
            if few([n for n, (a, b) in enumerate(zip(rows[first], rows[second], strict=True)) if a != b]):
                return True
    return any(few([n for n, value in enumerate(row) if value]) for row in _reduced(rows))


def _reduced(rows: list[list[int]]) -> list[list[int]]:
    rows = [list(row) for row in rows]
    top = 0
    for column in range(len(rows[0]) if rows else 0):
        found = next((n for n in range(top, len(rows)) if rows[n][column]), None)
        if found is None:
            continue
        rows[top], rows[found] = rows[found], rows[top]
        inverse = pow(rows[top][column], -1, PRIME)
        rows[top] = [value * inverse % PRIME for value in rows[top]]
        for n, row in enumerate(rows):
            if n != top and (factor := row[column]):
                rows[n] = [(a - factor * b) % PRIME for a, b in zip(row, rows[top], strict=True)]
        top += 1
    return rows[:top]
