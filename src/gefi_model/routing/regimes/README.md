# Disabled market-regime research candidates

This package compares descriptive market states on public synthetic tapes. The labels describe the current
episode. They carry a separately declared source identity and availability time and do not predict a
future return. The synthetic episode schedule sets the labels independently of the trailing threshold
rules, with sparse observations and a separate large distribution shift in the held-out period.
See the [transfer benchmark](transfer.md) for aligned reference returns, calibration and weak-label
filters, and the per-market reasons to retain the threshold control. The [generalization study](generalization.md) adds
embargoes, price-only comparisons and asset-family holdouts.

## Observation and fitting boundaries

Each market has a source digest, venue, asset, UTC epoch and fixed bar cadence. A point has a slot and a
recorded availability clock. At each decision the extractor uses the current and preceding contiguous
available prices. A gap, a known untradable row, or an unavailable price empties the trailing window. A
late primary observation is missing at the original cutoff. An auxiliary snapshot can supply peer
dispersion, quoted spread and a term spread only if it was known by that cutoff. Absent auxiliary values
are retained as missing components.

The feature vector uses fixed-point parts per million. It records trailing return, absolute mean
return, realized volatility, current drawdown from the trailing peak, peer-return range, current volume
relative to the trailing mean, quoted liquidity spread and long-minus-short term spread. The window,
market source, cutoff and input row digests identify the observation. No future smoothing is used.

A frozen study names every tape, the feature plan, thresholds, training and calibration windows, test
windows, and the held-out market and venue. The final time period is held out. Market and venue holdouts
do not enter any fit, scaler or calibrator. A training label must have arrived by the end of its assigned
training phase. The regularized softmax fits weights and scaling on learning rows, then selects from
four fixed temperatures on the separate training calibration period. Training means are used with
explicit missing indicators. Missing core features, out-of-support feature values and weak confidence
can withhold a classification.

| Arm | Decision rule |
| --- | --- |
| Threshold | Predeclared drift and realized-volatility limits on the currently observable window. |
| Persistence | The threshold requires repeated states within the same market before it switches. |
| Pooled and local | Compact L2-regularized three-class softmax with pooled or market-specific training. The local arm has no fit for an entirely held-out market or venue. |
| Filtered | The pooled emission, forward-only probability smoothing and a cumulative probability-jump reset. Gaps and missing or out-of-support observations reset the filter. |
| Permuted labels and constant | Fixed-seed training-label permutation and a feature-free training class prior. The evaluator scores the true labels. |

Reports include balanced accuracy with abstentions in the denominator, class recall, Brier and
confidence calibration on covered rows, coverage, false transitions and detection delay. Paired
correctness differences include abstentions and use fixed contiguous blocks that never cross a market,
fold or calendar gap. The intervals are descriptive, unadjusted synthetic comparisons. They are
unavailable with too few blocks and do not authorize any route.

## Artifact and review

`evaluate(study, tapes)` returns a mock comparison with disabled candidate records, feature lineage,
settings, fitted weights and scaler, temperature, seed, and exact training and calibration digests.
It exports a `#117` unavailable small-classifier arm with reason `routing_case_evidence_required`.
Descriptive fixture classifications do not supply the measured routed-task control and paired evidence
required by that experiment contract. The existing routing catalogue and promotion gates are unchanged.
The disposition keeps the control.

The product reference at the pinned revision keeps data used to fit candidates separate from outer-test
predictions. This experiment uses the same boundary for descriptive-regime comparisons.
[Pinned GF-M71 evaluation](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/boosted_alpha_evaluation.py#L1-L46)

Run the invariance checks and benchmark from the repository root.

```bash
uv run pytest -q tests/inference/test_market_regimes.py
PYTHONPATH=tests uv run python tests/inference/benchmark_market_regimes.py
```

The original benchmark at `0d21281e982d35967bb2a24e175d1732fea55bdf` used 288 eligible descriptors across
development and held-out folds. In the 180
held-time opportunities, the pooled classifier scored 78.33% balanced accuracy at 81.67% coverage.
The threshold control scored 58.89% at 82.78% coverage. The forward filter scored 77.22% at 82.22%
coverage. The pooled arm reduced covered-row Brier from 0.452450 to 0.114802 but its confidence
calibration error rose from 0.011409 to 0.145215. It produced 4 false transitions versus 14 for the
threshold and a median detection delay of 0 bars versus 5 over detected transitions. Each missed
1 of the 10 true transitions. On the held-out FX venue, pooled balanced accuracy was 47.22% versus a
38.89% threshold, with coverage of 17 of 36 for both and a paired correctness interval including zero.
The permuted-label and constant controls issued no classifications in the held-time period.

| Candidate | p95 scoring at the held period | CPU per accepted row | Serialized parameters or artifact |
| --- | ---: | ---: | ---: |
| Threshold | 4.247 µs | 4.037 µs | 167 B |
| Persistence | 4.767 µs | 3.608 µs | 167 B |
| Pooled logistic | 13.200 µs | 11.621 µs | 2,040 B |
| Forward filter | 16.184 µs | 14.002 µs | 2,041 B |

Linux x86-64, Python 3.12.14. The complete comparison used 797.53 ms CPU and 31.42 MiB peak process
RSS. Timing covers already computed descriptors for the per-arm replay. No monetary cost was incurred
or estimated. Study SHA-256 `38495ba3ad50639e609b52180f0c651016da1f6297d2976da648ea9cd3ce313a`.
Prediction SHA-256 `1f101a7a97220c8a4b17eee06e3c0d1761715aa996567769abaa8fba1cf15eff`.

Independent review, approved market observations and labels, formal holdout custody, and comparable
routing evidence are required before qualification. The package is additive and can be reverted
without changing routes or migrating persisted data.
