# Synthetic macroeconomic laboratory

The laboratory generates two fictional economies, applies five isolated shocks and compares four forecast methods.
Its report is marked `integration: mock` and `qualification: unavailable`. The round-trip output is an exercise in
forecast evaluation. Real GF-M01 accuracy, policy effects, execution latency and commercial readiness were unavailable.
The [independent review](macro-laboratory-independent.md) reproduces the benchmark and tests alternate structures,
publication stresses and the two partial-support regressions.
The [v2 panel](macro-laboratory-panel.md) adds employment growth, policy rates, another held-out economy and
coverage-adjusted scoring through the same benchmark entry point.

## Reproduce the study

Run from the model checkout with Python 3.12 and the locked repository dependencies.

```bash
uv run python tests/evaluation/benchmark_macro_lab.py --seed 275 --runs 5 --output /tmp/gefi-macro-275.json
uv run pytest -q tests/evaluation/test_macro_lab.py tests/evaluation/test_forecast_reliability.py
```

The benchmark prints separate process CPU and elapsed wall time, a digest of the deterministic report, and amortized CPU
cost per holdout forecast. The report carries parameters, scenarios, source-release digest, forecast origins, individual
forecasts, outcome dates and vintages, and all score cells. Numeric report fields use decimal text with eight digits
after the decimal point. The simulator and regularized model use binary floating-point arithmetic. Recheck the digest on
the stated runtime before comparing across implementations.

On the shared Linux host, seed 275 gave five byte-equivalent canonical reports with digest
`4a2bf0eca208b1b92816b757e50aa8150a7d07242f5b49e8edd12ba0437c83e4`. Its release digest was
`282646b0b25eb44911373c0dbd133996839c13db3cab57d87f399b89f838ae6f`. Median CPU was 0.536 s, wall time 0.550 s and
amortized CPU cost 1.047 ms per method forecast. Each run generated 512 holdout method forecasts, along with scenario
generation, calibration, two-vintage scoring and the audit ledger. It used no paid compute or model weights.
An independent Decimal calculation using the exported ledger matched MAE, bias, coverage, Brier and paired MAE
differences in all 128 score cells within 0.00000003 of the displayed values.

## Scenario model card

| Parameter | Meridian | Ridgetown |
| --- | ---: | ---: |
| Trade exposure | 0.75 | 0.28 |
| Energy import exposure | 0.82 | 0.25 |
| Variable-rate corporate debt share | 0.65 | 0.22 |
| Monetary feedback to inflation | 0.52 | 0.18 |
| Fiscal space | 0.40 | 0.85 |

Each path starts with invented output, price, employment and credit indices at 100. Cash begins at 60 fictional monetary
units. The equations propagate demand and trade exposure to real activity, the policy rate and debt structure to credit and
debt service, and energy and currency depreciation to prices and imported input costs. Employment follows real growth and
the policy rate. Cash closes at opening cash plus receipts less payroll, energy, imported inputs and debt service. Payments
are monthly and the debt principal is fixed at 110 fictional units. The schedule carries balances forward, including
negative balances. The example makes no assumption about a GeFi field or a firm's ability to refinance.

The rate, fiscal, energy, depreciation and external-demand shocks begin in January 2049 and decay monthly. The baseline
and each shock share the same exogenous draws and pre-shock state. The report shows a pre-shock month and twelve months
of responses. For seed 275, the rate shock reduced December closing cash by 2.81 units in Meridian and 1.18 in
Ridgetown. The energy shock reduced it by 4.46 and 0.31 units respectively. A shifted cycle begins in 2050Q1 and
changes cycle phase, import costs and the credit equation. The parameters encode mechanisms by construction. The scenario
paths supply no empirical causal identification or financial recommendation.

## Forecast registration

- Forecast targets are percentage changes in quarterly mean real output from the previous quarter and percentage changes
  in quarter-end CPI from the same quarter end a year earlier. The contraction event is negative real growth in the
  target quarter. It has no official recession-dating authority.
- Training uses Meridian reference quarters before 2045Q1. It freezes fitting publications and receipts at the first day
  of 2045Q1. The regularized model learns scaling, mean imputation and coefficients inside that training cut. Its
  feature rows reproduce the matching horizon of each historical reference quarter. The existing bridge uses complete
  monthly training averages and the available monthly average for the prediction quarter.
- Calibration uses Meridian's 2045Q1 to 2047Q4 forecasts and first releases received by the start of 2048Q1. An empirical
  residual band uses the finite-sample rank for nominal 80% coverage and requires at least eight residuals. Contraction
  probabilities count how many calibrated residuals move the point estimate below zero.
- Score quarters are 2048Q1 through 2051Q4, split at 2050Q1. Ridgetown contributes no fit or calibration rows. Its observed
  lags remain available at its forecast origins. The early cutoff is day 21 of the second month of the quarter. The late
  cutoff is day 16 of the first month after the quarter. Indicator delays differ across series and economies.
- Compare last available, same quarter last year, the existing independent bridge and ridge distributed lags. The ridge
  uses the quarter and one-quarter lag of five indicator means and their observed fractions, plus the latest available
  value of the previous target quarter. Its fixed standardized penalty is 4. No tuning uses a scoring period.
- Available features require both publication and receipt by the origin. A newer received vintage cannot be displaced
  by late delivery of an earlier one. The tape includes null releases, a later-starting survey, simulated seasonal
  adjustment and weight revisions, and rates recomputed from rebased activity or price indices. This is a fixed
  synthetic calendar. It does not interpret real providers' seasonal specifications, weights, holidays or base changes.
- Score first release and benchmark vintage 3 separately at the fixed study close. Unknown outcomes and already-public
  targets stay in the planned denominator. Paired MAE differences use only shared forecasts with an observed target.
  The report gives the complete denominator, one-sided availability and missing reasons. It makes no pooled winner claim.

The development-window revision example holds the fit fixed while adding new keys, then replaces previously available
values with their revisions, then refits on the same permitted history. For seed 275, the growth revision is
0.85748 pp to 0.64328 pp, with contributions of −0.22231 pp from new releases, −0.00249 pp from corrections and
+0.01060 pp from refitting. The decomposition depends on this order. Scored forecasts keep their fit frozen.

## Results and limitations

Late first-release growth MAE and empirical interval coverage for seed 275. Each row has eight paired quarters.
A percentage-point error is a difference between two reported growth rates.

| Economy and cycle | Last MAE | Seasonal MAE | Bridge MAE | Ridge MAE | Bridge coverage | Ridge coverage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Meridian reference | 0.386 | 0.820 | 0.279 | 0.198 | 100% | 100% |
| Meridian shifted | 0.714 | 1.276 | 0.287 | 0.531 | 100% | 12.5% |
| Ridgetown reference | 0.675 | 0.260 | 0.292 | 0.240 | 100% | 62.5% |
| Ridgetown shifted | 0.615 | 0.635 | 0.239 | 0.404 | 100% | 25% |

The forecast report provides MAE, signed bias, interval support, width and empirical coverage for every
economy, horizon, cycle and vintage. It also provides contraction Brier scores and four reliability bins.
A turning point begins at the first negative quarter after a known nonnegative one. Timely and one-quarter-late
detections, misses, pending follow-up, false alarms in nonnegative quarters and unknown transitions are counted.
The shifted-cycle growth results show deterioration for ridge in both economies. On Ridgetown's shifted late
first-release inflation cell, ridge MAE was 0.886 pp and last available was 0.309 pp.
Repeat with `--seed 276`, `--seed 277` and `--seed 278` to check seed sensitivity under the same registration.
Across those seeds, the bridge had lower late first-release growth MAE in all 12 economy-cycle comparisons.

Eight quarters per score cell and eleven typical calibration residuals give coarse estimates. Serial dependence and
the designed shift limit interval interpretation. The synthetic dynamics privilege some indicator relationships by
construction. A dynamic-factor model was outside this small comparison. Independent review, a lawful historical
publication tape, approved holdouts and a real-data qualification study are required to assess GF-M01.

## Related assurance

- [#153](https://github.com/GenerativeFinance/model/issues/153) already has protections in
  [`27df1a5886c97ea82fc3c3b4390144225afeb719`](https://github.com/GenerativeFinance/model/commit/27df1a5886c97ea82fc3c3b4390144225afeb719).
  The existing reliability tests cover absent, null and already-public quarters with and without predeclared exclusions.
  The lab adds the same missing-quarter controls against its own registered denominator and paired-report output.
- The product GF-M01 file has blob `8fa64ab8624cd1770943356f0c4d50118d8e1feb` at the repository product pin
  `a81d26931d59006789e1157a0260df00c39da205`, the #275 reference revision
  `cc38353703a7134e98afc50ff41cb3a9e31203db`, and the audited product main
  `1b134dd59f1398e8264b7fb51e5cb3c15a38a809`. The source defines the single-geography bridge and admissible
  transforms. The lab compares its Python bridge oracle with a ridge candidate under a synthetic data cut. [Pinned product source](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/macro_nowcast.py#L1-L23)
- [#158](https://github.com/GenerativeFinance/model/issues/158) still requires owner definitions for bookings,
  pending receipts, invoice IDs, zero-invoice dates and age, tied allocation in GF-M19, and GF-M02 report details.
  The owner questions, including the later GF-M48 and GF-M81 items, remain open. No synthetic cash schedule
  defines those contracts. [Existing audit](ADAPTERS.md#where-the-documents-are-silent)

The benchmark writes only its requested report. Roll back by removing this commit and any locally generated report.
The established forecast commands and product contracts require no migration.
