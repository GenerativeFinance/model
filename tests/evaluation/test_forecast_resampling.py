"""Gaps in the calendar, one-sided answers, and the two sampling policies. Everything is synthetic."""

from __future__ import annotations

import random
import tracemalloc
from fractions import Fraction
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.forecast import data, harness, methods, resampling, scenarios

STUDY = scenarios.book()["studies"][0]
RULE = {"unit": "target_period", "policy": resampling.CALENDAR, "seed": 3, "resamples": 200, "block_quarters": 2}
OLD = {**RULE, "policy": resampling.CIRCULAR}
WIN, NONE = "better_on_this_synthetic_sample", "inconclusive"


def cell(period: str, error: int | None) -> dict[str, Any]:
    missing = "no_answer" if error is None else None
    return {"period": period, "error": None if error is None else Fraction(error), "missing": missing}


def compared(model: list[int | None], naive: list[int | None], first: int = 16, **rule: Any) -> dict[str, Any]:
    study = {
        "resampling": {**RULE, **rule},
        "horizons": {"h": 1},
        "exclusions": [],
        "smallest_useful_gain": "0.02",
    }
    names = [data.quarter(first + i) for i in range(len(model))]
    return harness._paired(
        study,
        [cell(p, e) for p, e in zip(names, model, strict=True)],
        [cell(p, e) for p, e in zip(names, naive, strict=True)],
    )


# ---------------------------------------------------------------- by hand


def test_the_old_rule_joined_two_quarters_that_are_half_a_year_apart() -> None:
    """2044Q1 to 2046Q3 without 2045Q2. By position, 2045Q1 and 2045Q3 are neighbours. In the calendar they are not."""
    quarters = [q for q in range(16, 27) if q != 21]
    assert [data.quarter(q) for q in quarters[4:6]] == ["2045Q1", "2045Q3"]
    by_position = [[quarters[(s + k) % 10] for k in range(2)] for s in range(10)]
    assert [b for b in by_position if b[1] != b[0] + 1] == [[20, 22], [26, 16]]
    # Runs of 5 and 5: four blocks of two in each, and two and two of them next to each other.
    assert resampling.runs(quarters) == [(0, 5), (5, 5)]
    pairs = [(q, Fraction(-1 - q % 3)) for q in quarters]
    found, said = resampling.interval(pairs, RULE, looks=1)
    assert found is not None
    assert (said["run_lengths"], said["eligible_blocks"], said["blocks_per_draw"]) == ([5, 5], 8, 4)
    # The old rule gives no number for such a series.
    none, why = resampling.interval(pairs, OLD, looks=1)
    assert (none, why["why"], why["membership_digest"]) == (None, "a_gap_and_a_policy_for_series_without_one", None)


def test_an_interval_by_hand() -> None:
    """Eight quarters with differences 0 0 0 0 0 0 0 8, blocks of two. One of the seven blocks sums up to 8.

    Four blocks are drawn, so a draw with j of them has the mean j * 8 / 8 = j. The blocks have the mean 8/14 = 4/7 and
    the sample has 1, so everything moves by 3/7. The interval is cut after five of 200
    draws on each side. Most draws have no such block, about 20 have two or more, and about two have three or more.
    """
    pairs = [(q, Fraction(8 if q == 7 else 0)) for q in range(8)]
    found, _ = resampling.interval(pairs, RULE, looks=1)
    assert found is not None
    assert found[0] == Fraction(3, 7)
    assert found[1] - Fraction(3, 7) == 2


def test_the_folds_add_up_and_one_sided_answers_are_named() -> None:
    model: list[int | None] = [1, 1, 1, 1, None, 1, 1, 1, 1, 1, None]
    naive: list[int | None] = [3, 3, 3, 3, 3, 3, 3, 3, 3, None, None]
    folds = compared(model, naive)["folds"]
    assert folds == {
        "registered": 11,
        "excluded": 0,
        "eligible": 11,
        "both": 8,
        "model_only": 1,
        "baseline_only": 1,
        "neither": 1,
        "neither_because": {"unanswered": 1},
    }
    result = harness.run(
        {**STUDY, "exclusions": ["2046Q3"]}, data.generate("linked", 7, 40), methods.bridge, method_digest="0" * 64
    )
    for horizon in result["horizons"].values():
        f = horizon["against_baseline"]["folds"]
        assert f["registered"] == f["excluded"] + f["eligible"] == len(STUDY["target_periods"])
        assert f["eligible"] == f["both"] + f["model_only"] + f["baseline_only"] + f["neither"]
    said = result["horizons"]["nowcast-m3"]["against_baseline"]["sampling"]
    assert (said["run_lengths"], said["blocks_per_draw"], said["eligible_blocks"]) == ([10, 13], 5, 17)


def test_silence_of_either_side_prevents_a_win() -> None:
    n = 16
    assert compared([1] * n, [3] * n)["conclusion"] == WIN
    for at in range(3, 13):
        quiet: list[int | None] = [None if i == at else 1 for i in range(n)]
        loud: list[int | None] = [None if i == at else 3 for i in range(n)]
        found = compared(quiet, [3] * n)
        assert (found["conclusion"], found["why"]) == (NONE, "the_model_is_silent_where_the_baseline_answers"), at
        found = compared([1] * n, loud)
        assert (found["conclusion"], found["why"]) == (NONE, "the_baseline_is_silent_where_the_model_answers"), at
        # An outcome that never came is a gap for both. It could be the quarter that decides (issue 153), so no win.
        found = compared(quiet, loud)
        assert (found["conclusion"], found["why"]) == (NONE, "registered_quarters_are_scored_on_neither_side"), at


def test_leaving_out_hard_quarters_never_helps() -> None:
    rng = random.Random(5)  # noqa: S311 - reproducible cases
    seen = set()
    for _ in range(300):
        n = rng.randint(8, 24)
        shift = rng.choice((-3, 0, 3))
        naive: list[int | None] = [rng.randint(3, 6) for _ in range(n)]
        model: list[int | None] = [max(0, (e or 0) + shift + rng.randint(-2, 2)) for e in naive]
        full = compared(model, naive)["conclusion"]
        # The quarters in which the model lost most are not answered.
        worst = sorted(range(n), key=lambda i: (naive[i] or 0) - (model[i] or 0))[: rng.randint(1, 4)]
        part = compared([None if i in worst else e for i, e in enumerate(model)], naive)["conclusion"]
        assert part != WIN
        seen.add((full, part))
    assert {(WIN, NONE), ("worse", "worse"), ("worse", NONE)} <= seen


# ---------------------------------------------------------------- blocks


@pytest.mark.parametrize("length", [2, 3, 4])
def test_no_block_crosses_a_gap(length: int, monkeypatch: pytest.MonkeyPatch) -> None:
    held: list[Any] = []

    def kept(value: Any) -> str:
        held.append(value)
        return digest(value)

    monkeypatch.setattr(resampling, "digest", kept)
    rng = random.Random(length)  # noqa: S311 - reproducible cases
    intervals = 0
    for _ in range(200):
        quarters = [q for q in range(40) if rng.random() < 0.93]
        held.clear()
        found, said = resampling.interval(
            [(q, Fraction(rng.randint(-5, 5), 7)) for q in quarters], {**RULE, "block_quarters": length}, looks=2
        )
        assert sum(said["run_lengths"]) == len(quarters)
        if found is None:
            assert not held
            continue
        intervals += 1
        blocks = [[data.quarter_index(name) for name in block] for block in held[0]["blocks"]]
        assert len(blocks) == said["eligible_blocks"]
        assert all(
            block == list(range(block[0], block[0] + length)) and set(block) <= set(quarters) for block in blocks
        )
        assert {q for block in blocks for q in block} == set(quarters)
        assert said["blocks_per_draw"] * length <= len(quarters)
    assert intervals > 10


def test_too_little_support_gives_no_interval() -> None:
    def why(quarters: list[int], length: int = 2) -> str:
        found, said = resampling.interval(
            [(q, Fraction(-9)) for q in quarters], {**RULE, "block_quarters": length}, looks=1
        )
        assert (found is None) == (said["why"] is not None)
        return str(said["why"])

    assert why([]) == "no_pairs"
    assert why(list(range(7))) == "fewer_than_eight_targets"
    assert why(list(range(8))) == "None"
    assert why([*range(10), 11]) == "a_run_is_shorter_than_a_block"
    assert why(list(range(8)), 3) == "fewer_than_four_separate_blocks"
    # One block that is as long as the series would always be the same draw, and its interval a single point.
    assert why(list(range(8)), 8) == "fewer_than_four_separate_blocks"
    found, said = resampling.interval([(q, Fraction(-9)) for q in range(8)], {**OLD, "block_quarters": 8}, looks=1)
    assert (found, said["why"]) == (None, "fewer_than_four_separate_blocks")


def test_a_quarter_that_is_there_twice_is_refused() -> None:
    for quarters in ([1, 2, 2, 3], [1, 1]):
        with pytest.raises(EvalError) as error:
            resampling.interval([(q, Fraction(0)) for q in quarters], RULE, looks=1)
        assert error.value.code == "target_period_duplicate"


# ---------------------------------------------------------------- the policies on the registered study


def study(policy: str = resampling.CALENDAR, kind: str = "linked", **changes: Any) -> dict[str, Any]:
    more = {**STUDY, "resampling": {**STUDY["resampling"], "policy": policy}, **changes}
    return harness.run(more, data.generate(kind, 7, 40), methods.bridge, method_digest="0" * 64)


def test_the_old_policy_repeats_the_old_numbers() -> None:
    """Copied from a run of the code of 20b3e44, before policies had names."""
    before = {
        ("linked", "nowcast-m3"): ["-1237479484723/4800000000000", "-837378103893/8000000000000"],
        ("linked", "nowcast-m2"): ["-1017332629067/4000000000000", "-2277392153243/24000000000000"],
        ("break", "nowcast-m3"): ["-1650603973413/8000000000000", "58669050397/75000000000"],
        ("break", "nowcast-m2"): ["-2127038908321/12000000000000", "2217662360479/2400000000000"],
    }
    for (kind, horizon), expected in before.items():
        found = study(resampling.CIRCULAR, kind)["horizons"][horizon]["against_baseline"]
        assert found["interval"] == expected
        assert found["sampling"]["replay_only"] is True
        assert found["conclusion"] == (WIN if kind == "linked" else NONE)
        now = study(kind=kind)["horizons"][horizon]["against_baseline"]
        assert (now["interval"] != expected, now["sampling"]["replay_only"]) == (True, False)
        assert now["conclusion"] == found["conclusion"]


def test_two_runs_are_equal_and_every_choice_changes_the_identity() -> None:
    first = study()
    assert first["result_digest"] == study()["result_digest"]

    def member(result: dict[str, Any]) -> str:
        return str(result["horizons"]["nowcast-m3"]["against_baseline"]["sampling"]["membership_digest"])

    others = [
        study(resampling={**STUDY["resampling"], **change})
        for change in ({"seed": 12}, {"resamples": 2001}, {"block_quarters": 3})
    ]
    others += [study(resampling.CIRCULAR), study(exclusions=["2046Q3"])]
    assert len({member(r) for r in [first, *others]}) == 6
    assert len({r["result_digest"] for r in [first, *others]}) == 6
    assert (first["qualified"], first["deployment"]) == (False, "denied")


def test_the_draws_themselves_are_in_the_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another generator with the same seed, as a new version of a library may bring."""
    pairs = [(q, Fraction(q % 5)) for q in range(12)]
    first = resampling.interval(pairs, RULE, looks=1)[1]["membership_digest"]
    real = random.Random
    monkeypatch.setattr(random, "Random", lambda seed: real(f"other:{seed}"))
    assert resampling.interval(pairs, RULE, looks=1)[1]["membership_digest"] != first


def test_a_leak_is_invalid_also_when_the_interval_favours_it() -> None:
    @methods.each
    def peeks(request: methods.Request) -> methods.Answer:
        found = [r for r in request["rows"] if (r["series"], r["period"]) == (data.TARGET, request["target_period"])]
        return {"estimate": found[0]["value"], "lower": None, "upper": None} if found else methods.bridge([request])[0]

    result = harness.run(
        {**STUDY, "exclusions": ["2046Q3"]}, data.generate("linked", 7, 40), peeks, method_digest="0" * 64
    )
    found = result["horizons"]["nowcast-m3"]["against_baseline"]
    assert Fraction(found["interval"][1]) < -Fraction(STUDY["smallest_useful_gain"])
    assert (found["conclusion"], found["why"]) == ("invalid", "future_leak")


RESAMPLING = STUDY["resampling"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"schema": "gefi.model.forecast-study.v1"}, "study_fields"),
        ({"resampling": {k: v for k, v in RESAMPLING.items() if k != "policy"}}, "resampling_policy_undeclared"),
        ({"resampling": {**RESAMPLING, "policy": "calendar_runs.v2"}}, "resampling_policy_undeclared"),
        ({"resampling": {**RESAMPLING, "resamples": 0}}, "resampling_count"),
        ({"resampling": {**RESAMPLING, "resamples": 119}}, "resampling_count"),
        ({"resampling": {**RESAMPLING, "resamples": 100_001}}, "resampling_count"),
        ({"resampling": {**RESAMPLING, "resamples": True}}, "resampling_count"),
        ({"resampling": {**RESAMPLING, "resamples": 2000.0}}, "resampling_count"),
        ({"resampling": {**RESAMPLING, "seed": "11"}}, "resampling_seed_undeclared"),
        ({"resampling": {**RESAMPLING, "block_quarters": 25}}, "resampling_block_too_long"),
        ({"resampling": {**RESAMPLING, "block_quarters": -4}}, "resampling_block_undeclared"),
        ({"resampling": {**RESAMPLING, "note": "x"}}, "resampling_fields"),
        ({"target_periods": []}, "target_period_unreadable"),
        ({"target_periods": ["2044Q5"]}, "target_period_unreadable"),
        ({"target_periods": ["2044Q1", "2044Q1"]}, "target_period_duplicate"),
        ({"target_periods": STUDY["target_periods"][::-1]}, "target_periods_unsorted"),
        ({"horizons": {}}, "horizon_duplicate"),
        ({"horizons": {"a": 1, "b": 1}}, "horizon_duplicate"),
        ({"horizons": {"a": "1"}}, "horizon_duplicate"),
        ({"exclusions": ["2046Q3", "2046Q3"]}, "exclusion_unknown"),
        ({"interval_level": "1"}, "interval_level"),
        ({"interval_level": "0"}, "interval_level"),
        ({"interval_level": 0.8}, "study_number"),
        ({"interval_level": "nan"}, "study_number"),
        ({"smallest_useful_gain": "-1"}, "study_number"),
    ],
)
def test_a_wrong_study_is_refused_before_a_method_is_asked(change: dict[str, Any], code: str) -> None:
    def never(requests: Any) -> Any:
        raise AssertionError("the method was asked")

    with pytest.raises(EvalError) as error:
        harness.run({**STUDY, **change}, data.generate("linked", 7, 40), never, method_digest="0" * 64)
    assert error.value.code == code


def test_ten_times_as_many_quarters_need_no_memory_for_their_draws() -> None:
    def peak(count: int, resamples: int) -> int:
        pairs = [(q, Fraction(q % 7 - 4, 100)) for q in range(count) if q % 50 != 49]
        tracemalloc.start()
        found, _ = resampling.interval(pairs, {**RULE, "block_quarters": 4, "resamples": resamples}, looks=3)
        used = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert found is not None
        return used

    small, large = peak(24, 2000), peak(240, 2000)
    # Every draw keeps one number. The rows of 2000 draws over 240 quarters would be 480000 of them.
    assert large < 1_000_000
    assert large - small < 800_000
