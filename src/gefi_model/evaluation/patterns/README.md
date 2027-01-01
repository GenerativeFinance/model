# Point-in-time market patterns

This Python library recognizes historical events and evaluates separately declared directional forecasts.
The supplied fixtures and trials carry `integration: mock`. No protected holdout labels are included.
See the [cross-market campaign](cross-market.md) for the frozen market and family search, costed
comparison and falsification exercises.

## Recognition

A market declares one instrument, price unit, fixed UTC bar cadence, epoch and source. A finalized
bar supplies an ordinal slot, observed UTC timestamp, source revision, positive integer OHLC ticks
and optional volume. Its observed timestamp must be at or after the scheduled close. The detector
takes strictly increasing slots and nondecreasing observation times. Use a single authorized first
vintage from the ingestion layer. A corrected tape can form a separate replay with a new input digest.

Missing slots, late bars, halts, illiquidity, zero volume, splits and rolls break the contiguous
history and cancel unresolved episodes. Missing volume leaves price rules available while suppressing
volume confirmation. Corporate actions must reach the adapter as explicit discontinuities or be
handled by a separately verified price series. This library accepts rates-market bond prices.
A yield or a displayed strategy-return series needs a different detector contract. Resampling
aggregates complete aligned groups and makes constituent digests available. It cannot turn a group
with an unusable constituent into a valid bar. Market-specific calendars and surveillance for
unreported price adjustments depend on the upstream data.

| Event | First observable condition |
| --- | --- |
| Trend and range | Current bar crosses the declared directed-motion or high/low-width rules. An episode emits once per transition. |
| Breakout | The current close exceeds a threshold measured from the prior window's high or low. The level freezes at this bar. |
| Confirmed or false breakout | The required number of subsequent closes stay beyond the frozen level, or the first close returns inside it. |
| Drawdown and recovery | The close crosses the threshold relative to the prior peak, or later regains the peak after a detected drawdown. |
| Price gap and volume confirmation | An opening jump from the preceding close, or sufficient same-bar volume relative to the prior complete window on a breakout. |
| Volatility cluster | Three consecutive absolute close changes meet the registered threshold. |
| Double top and bottom | Two similar strict pivots bracket an opposite pivot and satisfy the depth rule. The second pivot is held until its right-hand bars arrive. A bar that is both a local high and a local low cannot fix their order. |
| Reversal candidate | A sufficiently large counter-move after a recognized trend. |

Each event carries its anchor, publication slot, first observable timestamp, confirmation delay,
detector identity, exact parameters, referenced cells and row digests, confidence basis,
rule-dependent uncertainty, and an invalidation condition. Source-cell references identify the
values behind the trigger. Keep the input tape to reproduce the full state leading to an event.
A breakout at slot 9 in the fixture remains a breakout when replayed with later data. Its
false-breakout event arrives at slot 10 and cites both the frozen history and the return inside.
Revisions or additional bars never rewrite the earlier event. Uncertainty here describes rule
and sampling dependence. It is not a forecast probability.

`recognition.score_events` consumes independently specified fixture annotations. A prediction can
match only one label from the same market, timeframe, event family and direction, at or after
the annotation's observable slot and within the tolerance. Counts, delay samples, abstention and
false alarms per 1,000 supplied bars are explicit. Unsent slots are counted separately from supplied
but ineligible bars. A fixture with no positive labels has undefined recall. The hourly replay and
three-hour replay preserve their separate denominators.

## Forecast and trading study

`Plan` freezes the exact input tapes and universe, including listing boundaries, declared delistings,
time and market holdouts, event family, rule variants, target, horizons, entry lag, costs and inference
parameters. All registered variants are evaluated. This reference uses no adaptive tuning. A missing
market, changed tape or duplicate configuration is rejected. Missing test folds stay visible and
prevent a successful study verdict.

- The evaluator rolls a training window before the embargo on every fold and purges training
  outcomes whose exit or availability overlaps the cutoff. The reserved market never trains
  any fit. The final time period is scored separately from development periods. This adapter
  runs public synthetic tapes. A custodian needs to retain any protected market or time holdouts
  and independently timestamp the registration before using the procedure on restricted data.
- The target is open-to-open direction. It is scored only after the exit bar has been received
  by the registered outcome cutoff. The earliest entry is strictly later than the forecast receipt.
  Missing or unusable bars on the scheduled path make a fill unavailable. Every arm receives
  the same features and target. The schedule separates successive opportunities enough to avoid
  overlapping positions within each market and horizon. Signal detection is independent of targets.
- Training-only mean and mean absolute deviation define a feature band. The pattern candidate
  uses training label frequencies conditioned on that band and the event direction, with a
  training-frequency fallback when the cell lacks observations. Baselines include flat,
  unconditional frequency, simple trend, simple reversion and a transparent prior-range rule.
  The latter is a baseline inspired by prior-range logic. Exact product conformance is checked
  separately on the overlapping GF-M53 event definition.
- Report directional accuracy, Brier loss, fixed-bin calibration, gross and net results, position
  turnover, drawdown and capital exhaustion. Net accounting subtracts registered per-side fees
  and slippage and annualized financing and short borrow over the declared elapsed time. Missing
  costs yield an explicit unavailable economic status while forecast accuracy remains scoreable.
  The portfolio simulation assumes a unit-notional position relative to current modeled capital
  at each opportunity and no position after exhaustion.
- Paired moving blocks are drawn deterministically within contiguous opportunity runs. Isolated
  short runs remain in headline results but their exclusions from uncertainty are reported.
  Interval membership, denominators, seeds, block lengths and the multiplicity adjustment across
  markets, partitions, horizons, registered variants and paired metrics are explicit. Positive
  gross results, insufficient comparisons and cost-unavailable cases have separate statuses.

### Rehearsal

From the repository root, run:

```bash
uv run pytest -q tests/evaluation/test_market_pattern_detection.py tests/evaluation/test_market_pattern_study.py
PYTHONPATH=tests uv run python tests/evaluation/benchmark_market_patterns.py
PYTHONPATH=tests uv run python tests/evaluation/check_pattern_product.py /path/to/read-only-gefi
```

The product check reads only the required tracked files at the named revision and evaluates
four synthetic as-of cases. It compares prior levels, event slots and failure or confirmation
timing. Product outcome statistics are outside this conformance check. The pinned references
were used for the reference boundary and for the separation between training and holdout
evidence. [GF-M53 breakout](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/breakout.py#L46-L91) · [GF-M71 evaluation](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/boosted_alpha_evaluation.py#L1-L40)

This is an additive evaluation library. Reverting the introducing commit removes the library
and public fixtures without migrating model data or making changes to the product. Independent
review of the definitions, controls and approved market evidence remains necessary for qualification.

### Synthetic benchmark results

These single-family figures are from the original replay at `5303ea10a7fe04257c283b46ccd16847184172d8`.

Linux x86-64, CPython 3.12.14, AMD EPYC 9V74, with repository checks running concurrently.
Each timing and process RSS measurement comes from a fresh process. Rows counted as supplied
exclude intentionally unsent calendar slots.

| Phase | Scheduled | Supplied | Elapsed | Peak process RSS |
| --- | ---: | ---: | ---: | ---: |
| Streaming recognition | 100,000 | 99,681 | 7.314 s | 26.29 MiB |
| Batch recognition, retaining events | 100,000 | 99,681 | 6.507 s | 43.43 MiB |
| Walk-forward study | 10,000 | 9,969 | 2.255 s | 44.16 MiB |
| Walk-forward study | 100,000 | 99,684 | 27.677 s | 208.22 MiB |

Streaming and batch each emitted 1,378 events with sequence SHA-256
`6b95a1a30ca537e30748ec085e1bf9bd0823219319eb29f3fd09bd1b8a8b7cb4` and identical
abstention counts. At the hourly cadence the four small annotated scenarios matched 11 of
11 planted events, with zero false alarms across 60 supplied bars and zero additional bars
of delay after each event's first admissible publication. Expect a one-bar wait for the fixture's
false breakout, measured from its initial crossing. Aggregation to three hours removed the
short-lived break from the closing series, so precision and recall for that label family
were undefined across the 20 coarser bars. These small fixtures exercise rule scope and do
not estimate field performance.

The compact two-bar equity arm's time holdout at 100,000 scheduled bars had 658 scored
opportunities. Its hypothetical mean went from +81.49 ppm gross to −4,124.64 ppm net
after registered costs. The multiplicity-adjusted paired interval against cash was
[−4,192.74, −4,056.29] ppm on 654 block-representable opportunities. The synthetic net-gain
hypothesis is rejected for this configuration. No real execution price or investment utility
was tested.

| Study size | Frozen plan SHA-256 | Canonical result SHA-256 |
| --- | --- | --- |
| 10,000 | `de6f9f4450126b765ff2af6eb1e6711f12941b4e97d3818df6dd97771db66d12` | `ff7cb70ae6c5971da4d37228c44b57ad6ef4f8d2e15f4da6fc8c7772f3801fba` |
| 100,000 | `4b841ed1f0a59e1887f4a9c7f826b00f18b566da7a7009a783a1882b3039afb5` | `a91a94ee5b5484738099385f25af293e1b51b8bde6cddcd51c8b9c02e65afa49` |
