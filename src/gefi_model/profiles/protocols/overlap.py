"""Whether sums over overlapping groups would show the sum over a small group.

Two totals that differ by one person show that person's part, and more totals can be added and subtracted with any
factors. Each round is a row of zeros and ones, with a column for each person. A combination shows a small group when it
is zero in every other column.

The search is exact and complete: integers only, and every combination counts. It ends at `MOST_WORK` steps with None,
which is no permission. It assumes that a person's part is the same in each round, which is the bad case. It does not
see a small group whose part merely outweighs that of others, what somebody knows from elsewhere, or other studies.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from itertools import combinations
from math import gcd

MOST_WORK = 5_000_000
Group = Mapping[str, str]
"""One round: participant to institution."""
Allowed = frozenset[int]
"""Columns that a combination may show."""
Rows = dict[int, list[int]]
"""Each under the place of its pivot. Before it has one, under a negative number."""


class _TooMuch(Exception):
    pass


def exposes_few(rounds: Sequence[Group], people: int, institutions: int) -> bool | None:
    """True when a group below one of the two limits is exposed. None when there is too much to compare."""
    sets = list({frozenset(item): item for item in rounds}.values())
    seen: dict[str, int] = {}
    owners: dict[str, set[str]] = {}
    for number, group in enumerate(sets):
        for name in group:
            seen[name] = seen.get(name, 0) | 1 << number
    for group in rounds:
        for name, owner in group.items():
            owners.setdefault(name, set()).add(owner)
    # Persons who took part in the same rounds cannot be told apart, so they share a column.
    size: dict[int, int] = {}
    houses: dict[int, set[str]] = {}
    for name, pattern in seen.items():
        size[pattern] = size.get(pattern, 0) + 1
        # Who changed the institution counts as a person, but adds no institution.
        houses.setdefault(pattern, set()).update(owners[name] if len(owners[name]) == 1 else ())
    if len(sets) ** 2 * len(size) > MOST_WORK:
        return None

    def few(which: Iterable[int]) -> bool:
        listed = list(which)
        return (
            sum(size[item] for item in listed) < people
            or len(set().union(*(houses[item] for item in listed))) < institutions
        )

    # One round, and the difference of two, at once. The search would find them too, but large limits make it long.
    bits = [1 << number for number in range(len(sets))]
    alone = [bit for bit, group in zip(bits, sets, strict=True) if group]
    if any(
        few(p for p in size if (p & s).bit_count() == 1) for s in (*alone, *(a | b for a, b in combinations(bits, 2)))
    ):
        return True

    def with_person(allowed: Allowed, column: int) -> Allowed | None:
        wider = allowed | {column}
        return wider if sum(size[item] for item in wider) < people else None

    def with_institution(allowed: Allowed, column: int) -> Allowed | None:
        """Together with every other column that adds no further institution."""
        named = set().union(*(houses[item] for item in allowed), houses[column])
        return frozenset(p for p in size if houses[p] <= named) if len(named) < institutions else None

    nobody = frozenset(pattern for pattern in size if not houses[pattern])
    search = _Search(sorted(size, key=lambda pattern: (-size[pattern], pattern)), len(sets))
    try:
        rows = search.independent()
        return search.finds(rows, frozenset(), with_person) or search.finds(rows, nobody, with_institution)
    except _TooMuch:
        return None


class _Search:
    """Looks for a combination of rounds that is zero in every column that may not be shown.

    The rows are kept so that each has a column of its own, its pivot, in which all others are zero. A combination uses
    a row only if it shows that row's pivot. So while no pivot is allowed there is none. Allowing each pivot in turn, and
    going on from there, therefore leaves nothing out.
    """

    def __init__(self, columns: list[int], rounds: int) -> None:
        self.columns, self.rounds, self.work = columns, rounds, 0

    def independent(self) -> Rows:
        """The rounds without those that follow from others."""
        rows: Rows = {-1 - n: [column >> n & 1 for column in self.columns] for n in range(self.rounds)}
        for place in range(len(self.columns)):
            spare = next((name for name, row in rows.items() if name < 0 and row[place]), None)
            if spare is not None:
                rows = self._pivot(rows, spare, place)
        return {place: row for place, row in rows.items() if place >= 0}

    def finds(self, rows: Rows, start: Allowed, wider: Callable[[Allowed, int], Allowed | None]) -> bool:
        waiting, met = [(start, rows)], {start}
        while waiting:
            allowed, rows = waiting.pop()
            barred = [n for n, column in enumerate(self.columns) if column not in allowed]
            grows = any(wider(allowed, self.columns[n]) is not None for n in barred)
            covered = [place for place in rows if self.columns[place] in allowed]
            self._count(len(self.columns) * (1 + len(covered)))
            for left, place in enumerate(reversed(covered)):
                other = next((n for n in barred if rows[place][n]), None)
                if other is None:
                    return True  # This row is the combination.
                if grows or left < len(covered) - 1:
                    rows = self._pivot(rows, place, other)
            for place in rows if grows else ():
                more = wider(allowed, self.columns[place])
                if more is not None and more not in met:
                    met.add(more)
                    waiting.append((more, rows))
        return False

    def _pivot(self, rows: Rows, old: int, new: int) -> Rows:
        """Whole numbers only, so nothing is rounded. The factor of a row does not matter."""
        self._count(len(rows) * len(self.columns))
        chosen = rows[old]
        found = {new: chosen}
        for place, row in rows.items():
            if place != old:
                if factor := row[new]:
                    row = [value * chosen[new] - factor * known for value, known in zip(row, chosen, strict=True)]
                    shared = gcd(*row) or 1
                    row = [value // shared for value in row]
                found[place] = row
        return found

    def _count(self, steps: int) -> None:
        self.work += steps
        if self.work > MOST_WORK:
            raise _TooMuch
