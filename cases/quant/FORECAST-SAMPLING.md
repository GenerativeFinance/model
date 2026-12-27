# How the forecast study is resampled

Belongs to `forecast.v1.json`. Refs #134. All data is invented. The hand values were written by the author of the code and
need a separate review.

**Decision, 27 December 2026.** A study names its sampling policy. The registered study uses `calendar_runs.v1`. A study
without a policy (`gefi.model.forecast-study.v1`) is refused, and results are now `gefi.model.forecast-result.v2`.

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
uv run pytest tests/evaluation/test_forecast_resampling.py
```

| Check | Result |
|---|---|
| Registered study, two horizons with answers | Both still `better_on_this_synthetic_sample`. The intervals changed |
| Two runs with one seed | Equal, digest `88cc7826fa04` for the reference method |
| 24 quarters, 2,000 draws | 7 ms, 94 kB at the peak |
| 240 quarters with the same number of draws (the interval alone, not a study) | 41 ms, 119 kB at the peak |
| 25 faults put into the rule and its use | All 25 noticed |

Four blocks are still few, and an interval from so few is narrow. `eval forecast diagnose` is the second hurdle and can
only take a gain away.
