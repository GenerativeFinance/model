# How the forecast study is resampled

Belongs to `forecast.v1.json`. Refs #134. All data is invented. The hand values were written by the author of the code and
need a separate review.

**Decision, 27 December 2026.** A study names its sampling policy. The registered study uses `calendar_runs.v1`. A study
without a policy (`gefi.model.forecast-study.v1`) is refused, and results are now `gefi.model.forecast-result.v4`.

## What was wrong

The old code left out the quarters that could not be compared and drew blocks from what remained, by position. Example:
2044Q1 to 2046Q3 without 2045Q2, blocks of two quarters.

| | Old rule | `calendar_runs.v1` |
|---|---|---|
| Blocks that can be drawn | 10 | 8 |
| Blocks that join quarters which are not neighbours | 2045Q1 with 2045Q3, and 2046Q3 with 2044Q1 | None |
| Blocks in one draw | 5 | 4, two for each run of five |

It also reported only one kind of silence: where the model gave no answer and the baseline did.

## The rule now

- Scored quarters fall into runs of consecutive quarters. A block lies inside one run. Nothing wraps around and no block
  is cut short.
- One draw has as many blocks as fit next to each other into the runs. A gap therefore never makes a sample look larger.
- Quarters at the edge of a run are in fewer blocks. The draws are moved to the mean of the sample to correct for that.
- There is no interval with fewer than eight pairs, with fewer than four separate blocks, or when a run is shorter than a
  block. The answer is then `inconclusive`, with the reason.
- If one side is silent on a quarter that the other side answers, there is no win. A model that is already `worse` stays
  so. Silence can still turn `worse` into `inconclusive`. Neither of the two supports a release.
- Each horizon reports how many registered folds were excluded, answered by both, by one side or by neither, the lengths
  of the runs, and a digest over the blocks and every draw.

## A second hurdle, 27 December 2026

Drawing blocks from a short series is too sure of itself. This was measured on pairs of methods that are equally good by
construction, where every win is a wrong one. The rule promises at most 2.5%. 1,000 samples for each line, seed 20261227:

| Quarters | Dependence between neighbours | Block | Wrong wins, blocks alone | Wrong wins, with the second hurdle |
|---|---|---|---|---|
| 8 | none | 2 | 9.9% | 2.0% |
| 16 | none | 4 | 9.1% | 2.1% |
| 24 | none | 4 | 5.5% | 1.6% |
| 24 | 0.3 | 4 | 9.1% | 3.2% |
| 24 | 0.6 | 4 | 12.6% | 4.5% |
| 24 | 0.6 | 2 | 15.8% | **11.5%** |
| 40 | 0.3 | 4 | 6.2% | 4.1% |
| 40 | 0.6 | 4 | 9.3% | 5.9% |

The first table had higher rates with dependence. Its series were rounded down in each step, so the two methods were not
equally good ([issue 153](https://github.com/GenerativeFinance/model/issues/153)). They are now rounded toward zero, in
thousandths.

So a claim, better or worse, now also needs the *separate groups*: each run is cut into as many groups as whole blocks
fit, and a t interval over the means of the groups has to agree. The method is that of Ibragimov and Müller (2010).

**The promise is still broken where neighbours depend strongly on each other**, most of all when the block is short. The
report names these cases (`promise_broken_in`), and `eval forecast diagnose` has a check for dependence that is longer than
the block. A real advantage of one standard deviation was found in 84.3% of samples with 24 quarters.

**Every `better` from before this change has to be calculated again.** The registered study keeps both of its wins.

## What else can no longer make a gain

| Way to a gain | Now |
|---|---|
| Hard quarters are excluded, or left out of the list without a word | They are scored as well. A gain that disappears with them is `the_gain_depends_on_what_was_left_out` |
| The outcome of a hard quarter is null, absent or dated before the origin | `registered_quarters_are_scored_on_neither_side`. `neither_because` counts the reasons. An honest study with such a quarter gets no gain either |
| A publication time in another spelling or zone sorts into the past | Refused. Only UTC to the second is read |
| Two first releases for one target: the first line of the file decided the score | Refused |
| A method is asked again after the search for leaks has shown it the future | The diagnosis uses the answers of the study itself. Requests are asked in the order of their origins |
| An interval only where it is easy | `intervals_for_some_forecasts_only` takes the gain away |
| The right share of misses, all on one side | `intervals_missed_on_one_side`, by an exact sign test at 5% |

The search for leaks now also moves each series alone by one unit, so that a use of one cannot hide behind the other.

Not solved: a study cannot show that it was written down before the run. Choosing the first and the last quarter, or the
best of many methods, still helps. The result says so (`registered_before_the_run: not_shown`).

## Shocks and break-even points

`eval forecast stress` puts 40 uniform shocks on the synthetic cash path: revenue cuts, late payment and delay. The product
and the reference agree on every path. All bills are collected or still owed, and no harder shock leads to a better month.
For each delay and late share it finds the smallest cut that loses the reserve, and the product confirms it together with
its neighbour one millionth below. Without late payment that is a cut of 40.1001%. No shock has a probability.

## Repeating an old result

`contiguous_circular.v1` is the old rule. Set it as `policy`, and a series without a gap gives exactly the old intervals:
four of them are fixed in the tests, from a run at `20b3e44`. With a gap it gives no interval. It is marked `replay_only`
and is not for new studies.

**Results made before this change no longer count**, with or without a gap, because they do not say how they were drawn.
Going back to the old policy repeats history. It makes no old result valid.

## Run it again

```bash
uv run gefi-model eval forecast reference
```

```bash
uv run gefi-model eval forecast calibration
```

```bash
uv run gefi-model eval forecast panel
```

```bash
uv run pytest tests/evaluation/test_forecast_resampling.py tests/evaluation/test_forecast_reliability.py
```

| Check | Result |
|---|---|
| Registered study, two horizons with answers | Both still `better_on_this_synthetic_sample`. The intervals changed |
| Two runs with one seed | Equal, digest `22eb0b21e426` for the reference method |
| 24 quarters, 2,000 draws | 7 ms, 94 kB at the peak |
| 240 quarters with the same number of draws (the interval alone, not a study) | 41 ms, 119 kB at the peak |
| 25 faults put into the rule and its use (first version) | All 25 noticed |
| 25 faults put into what was added on 27 December | All 25 noticed, three of them only after a test was added |
| Reports of `calibration`, `panel` and `stress` | Digests `cea1c2fdb0ad`, `f1bbc4a363ec` and `28829ed5c693` |

`eval forecast diagnose` is a further hurdle and can only take a gain away.
