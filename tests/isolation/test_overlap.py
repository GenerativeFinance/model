"""Sums over several rounds that together show too few. Every person and institution is invented."""

from __future__ import annotations

import random
from collections.abc import Iterator, Mapping, Sequence
from itertools import combinations, product

import pytest

from gefi_model.profiles.protocols import overlap
from gefi_model.profiles.protocols.overlap import exposes_few

LIMITS = [(2, 2), (3, 3), (2, 3), (4, 2)]


def by_trying(rounds: Sequence[str], owner: Mapping[str, str], people: int, institutions: int) -> bool:
    """Add and subtract the rounds with every small factor, and look at who is left.

    A smallest group has factors that are minors of a matrix of zeros and ones with one row less. For three rounds they
    lie between -1 and 1 and for four between -2 and 2, so no factor is missing here.
    """
    names, most = sorted(set("".join(rounds))), max(1, len(rounds) - 2)
    for factors in product(range(-most, most + 1), repeat=len(rounds)):
        left = [name for name in names if sum(f for f, r in zip(factors, rounds, strict=True) if name in r)]
        if left and (len(left) < people or len({owner[name] for name in left}) < institutions):
            return True
    return False


def families(names: str, most: int) -> Iterator[tuple[str, ...]]:
    groups = ["".join(item) for size in range(1, len(names) + 1) for item in combinations(names, size)]
    for count in range(1, most + 1):
        yield from combinations(groups, count)


def agree(rounds: Sequence[str], owner: Mapping[str, str], limits: tuple[int, int]) -> bool:
    found = exposes_few([{name: owner[name] for name in group} for group in rounds], *limits)
    assert found is by_trying(rounds, owner, *limits), (rounds, owner, limits)
    return found


@pytest.mark.parametrize("limits", LIMITS, ids=str)
@pytest.mark.parametrize(
    ("owner", "most"),
    [({n: n for n in "abcd"}, 4), ({n: n for n in "abcde"}, 3), (dict(zip("abcde", "AABBC", strict=True)), 3)],
    ids=["four-alone", "five-alone", "five-of-three"],
)
def test_every_small_study_agrees_with_trying(owner: dict[str, str], most: int, limits: tuple[int, int]) -> None:
    for rounds in families("".join(owner), most):
        agree(rounds, owner, limits)


def test_larger_studies_agree_with_trying_and_both_answers_occur() -> None:
    draw, answers = random.Random(44), []  # noqa: S311
    for _ in range(1500):
        owner = {name: draw.choice("ABCDEF") for name in "abcdefghi"}
        rounds = ["".join(n for n in owner if draw.random() < 0.6) or "abc" for _ in range(draw.choice((3, 4)))]
        answers.append(agree(rounds, owner, (3, 3)))
    assert min(answers.count(True), answers.count(False)) > 50


def cohorts(*rounds: str) -> list[dict[str, str]]:
    return [{name: name.upper() for name in group} for group in rounds]


@pytest.mark.parametrize(
    "rounds",
    [
        ("cdf", "bcde", "abe"),  # Second less first and third: a and f.
        ("aklm", "bopq", "aklmbopqc"),
        ("bcdef", "acdef", "abdef", "abcef", "abcdf", "abcde"),
    ],
)
def test_no_pair_of_rounds_shows_it(rounds: tuple[str, ...]) -> None:
    assert exposes_few(cohorts(*rounds), 3, 3) is True


def test_a_person_who_changes_the_institution_hides_nobody() -> None:
    """The difference is the one person z. Counted by institution, it looked like three persons of three."""
    before, after = {"a": "A", "b": "B", "c": "C"}, {"a": "D", "b": "B", "c": "C", "z": "Z"}
    assert exposes_few([before, after], 2, 2) is True
    same = [{"a": "A", "b": "B", "c": "C"}, {"a": "D", "b": "B", "c": "C"}]
    assert exposes_few(same, 3, 2) is False
    assert exposes_few(same, 3, 3) is True, "nobody can say that three institutions stand behind these"


def test_a_study_whose_rounds_stay_far_apart_exposes_nobody() -> None:
    teams = [[f"{team}{n}" for n in range(6)] for team in "abcdefgh"]
    rounds = [{name: name[1] for team in teams if team is not out for name in team} for out in teams]
    assert exposes_few(rounds, 6, 6) is False
    assert exposes_few(rounds, 7, 6) is True


def test_the_search_ends_and_says_that_it_did(monkeypatch: pytest.MonkeyPatch) -> None:
    draw = random.Random(7)  # noqa: S311
    names = [f"p{n}" for n in range(200)]
    rounds = [{name: name for name in names if draw.random() < 0.5} for _ in range(24)]
    assert exposes_few(rounds, 3, 3) is False
    enough = overlap.MOST_WORK
    monkeypatch.setattr(overlap, "MOST_WORK", 24**2 * 200)
    assert exposes_few(rounds, 3, 3) is None
    monkeypatch.setattr(overlap, "MOST_WORK", enough)
    assert exposes_few(rounds, 12, 12) is None
