from itertools import product

from subject import overdue


def test_order_and_limit():
    assert overdue({"b": 9, "a": 9, "c": 30, "d": 5}, 5) == ["c", "a", "b"]  # noqa: S101


def test_every_small_input_against_the_definition():
    for days in product(range(4), repeat=3):
        table = dict(zip("xyz", days, strict=True))
        expected = [n for age in (3, 2) for n in "xyz" if table[n] == age]
        assert overdue(table, 1) == expected  # noqa: S101
