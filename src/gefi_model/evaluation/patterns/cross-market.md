# Cross-market pattern studies

`Campaign` freezes one universe, split schedule, cost model, baseline and configuration budget across
distinct event families. The public fixture attempts two rule variants for trend, reversal candidate,
breakout, false breakout, volatility cluster and drawdown at one- and four-bar horizons. It simulates equity,
FX, bond-price, spot commodity and futures markets with different volatility and missingness schedules.
The commodity tape stops at a registered delisting and the futures tape marks contract rolls as
discontinuities. FX and futures stay outside every fit and appear only in the final test period.

The study keeps three forms of evidence separate.

- **Detection** uses independently scripted event slots and flat negative controls. The label tape and score
  have separate commitments. Labels are absent from forecasting input. Neutral events such as volatility
  clusters condition a forecast as observed events without encoding a direction.
- **Forecasting** compares all registered candidates and baselines on the same eligible marks, with directional
  accuracy, Brier loss, calibration and paired Brier gain versus the training-frequency baseline. Training
  fits use eligible rows inside the rolling window, purge exits and publications that cross the cutoff, and
  apply a three-bar embargo. Chronological outcomes become scoreable only by the registered cutoff.
- **Economics** uses the separately registered execution restrictions. An unavailable entry or exit removes the
  opportunity from every arm's economic denominator while leaving the mark-based label scoreable. Without
  borrow, a proposed short remains flat and the refusal is reported. The report distinguishes indicative
  `gross_ppm`, executable gross, net after fees, slippage, financing and borrow, and the number of costed
  opportunities. Unpriced rates still have forecast scores. Futures returns are illustrative price-based
  unit-notional changes. Margin, funding basis, bid depth and exchange rules would require executable inputs.

Every result retains market, horizon, time partition, attempted variant, scheduled and scored opportunities,
exclusions and paired interval membership. An empty required fold prevents confirmatory claims. The
confirmatory family is predeclared as two metrics × six families × two variants × two horizons × two
joint market/time holdouts, or 96 comparisons. The moving-block bootstrap uses Bonferroni-adjusted
nominal 95% intervals over this family, with 3,840 draws and contiguous three-opportunity blocks.
Other market-period rows report within-family adjusted exploratory intervals and support diagnosis.
The intervals describe fixture variation under the declared dependence model. Market-wide generalization and
robustness to longer dependencies or alternative cost schedules require separate evidence.

## Frozen replay and falsification

From the root, run these commands with an output directory outside the checkout.

```bash
mkdir -p "$OUT"
PYTHONPATH=tests uv run python tests/evaluation/benchmark_cross_market_patterns.py \
  --observations 10000 --register-only > "$OUT/manifest.json"
PYTHONPATH=tests uv run python tests/evaluation/benchmark_cross_market_patterns.py \
  --observations 10000 --expected-manifest "$OUT/manifest.json" > "$OUT/results.json"
jq '.campaign | {status, primary_markets, primary_multiplicity_looks, primary_results}' "$OUT/results.json"
```

Use the same commands with 100,000 observations for the larger run. The report includes all attempted rows
under `campaign.families[].study.results`, independent recognition under `recognition`, and the rejected
look-ahead experiment under `falsification`. `verify_campaign` replays from a separately retained manifest
and tapes and refuses reports that omit a market, variant or fold. Tests mutate future prices and verify the
earlier transform and predictions. They also halt the reserved market and verify the fit is unchanged and the
comparison is incomplete. An intentionally leaky comparison chooses the position after seeing the exit.
Its apparent profit is inadmissible because every call depends on a mark that arrived after its decision.
The no-edge, insufficient-pair and unavailable-cost statuses remain distinct.

The fixture code and reviewer-visible manifest are for synthetic conformance. Before protected evaluation,
an independent custodian must retain and timestamp registration and input commitments outside experimenter
control, with approved labels, markets, execution costs and thresholds. Revert the campaign commit to
remove the additive evaluation interface. There is no data migration. The existing pinned GF-M53 check
covers its documented overlap. [Pinned product evaluation boundary](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/boosted_alpha_evaluation.py#L1-L40)

## Measured synthetic results

Linux x86-64, CPython 3.12.14. Scheduled counts refer to five equal-length slot budgets. Supplied counts
reflect the early commodity termination and intentionally absent calendar rows. Scoring time includes all
six family studies and paired intervals. RSS is peak process memory.

| Scheduled | Supplied | Registration | Scoring | Peak RSS |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 9,718 | 0.255 s | 12.183 s | 45.40 MiB |
| 100,000 | 97,159 | 3.226 s | 107.239 s | 200.90 MiB |

Across each campaign, all 48 confirmatory candidate rows reported no demonstrated forecasting edge over the
training-frequency baseline and no positive net result. In the 100,000-slot run, the breakout study reported
417 scoreable marks with unavailable execution fills across folds and horizons. Outcome scores retained these
marks and economic scores excluded them. The 60 scripted positive recognition cases all matched their labels,
and the 60 flat controls emitted zero targeted false alarms. Five wide-trend cases arrived four bars after the
label. The other matched events arrived at the labelled slot. These counts describe the scripted shapes.

The compact four-bar breakout row in the final period illustrates subgroup denominators. All intervals are
paired against training frequency. Improvement in Brier loss or net P&L has a positive sign. Paired sample
counts show observations represented by eligible blocks. Values are rounded for display and the report retains
the exact fractions. Only FX and futures below are confirmatory.

| Market | Scored marks | Costed opportunities | Mean net, ppm | Brier gain interval, ppm (pairs) | Net gain interval, ppm (pairs) |
| --- | ---: | ---: | ---: | --- | --- |
| Equity | 489 | 475 | −706.64 | [−7,366.27, 10,081.53] (482) | [1,205.63, 5,858.57] (461) |
| FX | 529 | 521 | −2,334.94 | [−5,343.33, 4,192.90] (525) | [−2,009.71, 1,356.70] (516) |
| Rates | 509 | 0 | Costs unavailable | [−902.97, 13,697.23] (506) | Costs unavailable |
| Commodity | 202 | 194 | −1,228.20 | [−15,133.04, 11,929.95] (192) | [−975.49, 7,328.51] (182) |
| Futures | 443 | 426 | −3,328.20 | [−12,924.03, 10,501.37] (425) | [−3,350.51, 8,293.40] (394) |

Selective reporting could present the equity improvement over a losing baseline as portfolio profit. Its own
net return remained negative, and the complete report retains both transfer markets and all attempts. The
deliberately leaky futures comparison appeared to earn about +7,395 ppm net over 472 opportunities. All 472
required information unavailable at the decision time. The frozen replay keeps that comparison outside the
campaign's admitted results.

| Scheduled | Manifest SHA-256 | Canonical campaign result SHA-256 |
| ---: | --- | --- |
| 10,000 | `f766cee7243d86f85acea52c9abb286c3d43bc56de51b54271cfce201ecfdb1b` | `83f63321d866a85ddd5e3d6d29a72031af2153f2c8c3e91bedae69b52b1ea774` |
| 100,000 | `e67363c29c1c2c68e12c88bd8ad6988ba3435241bc1d6bddefa0eac363e775c7` | `c38b5ad17d8cce06df68b8cb2060a48e2e942d14b957d04472acc8e3058fd5ee` |
