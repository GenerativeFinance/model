# Independent review of the synthetic macroeconomic laboratory

The seed-275 report from [PR #313](https://github.com/GenerativeFinance/model/pull/313) was reproduced at
`04c3aba6d1296d1c418b5fba116e8c66de04b8b9` on Python 3.12. The proposed evaluator produced the same report
bytes and digest `4a2bf0eca208b1b92816b757e50aa8150a7d07242f5b49e8edd12ba0437c83e4`.
The follow-up uses public synthetic inputs with `integration: mock` and `qualification: unavailable`.

## What changed in the evaluator

Two independent regressions failed on model main at `699019d6e04992da2be629201796fd5bb1ca2e40`.

- With seven usable training quarters, ridge reported an error and aborted the evaluation. The report now records an
  unavailable ridge forecast in each registered slot. The bridge and naive forecasts keep their own support and scores.
- Omitted outcomes can leave a transition unknown. If the current outcome is observed and nonnegative, a prediction of
  contraction still counts as a false alarm. Transition support and the false-alarm count therefore have different
  denominators.

The independent tests also exercise seven calibration residuals, a benchmark target revision, a development-only
weight correction, and Decimal reconciliation of the second seed's score cells. At seven residuals the forecast points
remain available and the interval and probability are unavailable. A revision to the final target changes only its
benchmark-vintage scores. The weight-correction control changes an already visible release and has zero news and
refitting contributions.

## Registered stress comparison

Seeds 275 and 431 keep the original Meridian fit and calibration windows. The held-out economy keeps the same name in
each structure so the seeded disturbances can be compared under common draws. The importer and exporter vary several
structural assumptions together. The separate tape interventions change only receipt dates, credit values, or
availability of one first release.

All structures share the simulator's equations for growth, prices, credit, employment and corporate cash. The
indicators observe that simulated path with added noise. The structure comparison therefore tests transfer within
one equation family and the separate interventions test specific release failures.

| Structure | Trade exposure | Energy imports | Variable-rate debt | Policy feedback | Fiscal space |
|---|---:|---:|---:|---:|---:|
| Original Ridgetown | 0.28 | 0.25 | 0.22 | 0.18 | 0.85 |
| Leveraged importer | 0.51 | 0.94 | 0.92 | 0.72 | 0.25 |
| Fixed-rate exporter | 0.90 | 0.05 | 0.07 | 0.15 | 0.90 |

The tape controls multiply shifted-cycle credit releases by 2.5 and subtract 0.30, delay shifted-cycle credit
receipts by 28 days, or omit the third shifted-cycle growth first release. Each control starts from the original
held-out economy and has its own output. The code checks that the two credit interventions preserve the target
vintages, the three baseline forecasts and every ridge forecast before the shift. Every held-out variant preserves
Meridian's forecast ledger and development-window revision decomposition.

Late first-release growth errors in the shifted cycle are in percentage points. The report preserves both horizons,
targets, cycles, and vintages as well as paired support against the bridge.

| Seed | Held-out scenario | Paired quarters | Last available MAE | Seasonal MAE | Bridge MAE | Ridge MAE | Bridge / ridge coverage |
|---:|---|---:|---:|---:|---:|---:|---:|
| 275 | Original | 8/8 | 0.615 | 0.635 | 0.239 | 0.404 | 100% / 25% |
| 275 | Leveraged importer | 8/8 | 0.990 | 1.468 | 0.348 | 0.662 | 87.5% / 12.5% |
| 275 | Fixed-rate exporter | 8/8 | 0.916 | 1.684 | 0.306 | 0.439 | 87.5% / 37.5% |
| 275 | Credit reweighted | 8/8 | 0.615 | 0.635 | 0.239 | 0.446 | 100% / 37.5% |
| 275 | Credit receipts delayed | 8/8 | 0.615 | 0.635 | 0.239 | 0.497 | 100% / 37.5% |
| 275 | One first release omitted | 7/8 | 0.689 | 0.613 | 0.190 | 0.436 | 100% / 14.3% |
| 431 | Original | 8/8 | 0.642 | 0.454 | 0.341 | 0.436 | 62.5% / 62.5% |
| 431 | Leveraged importer | 8/8 | 0.714 | 1.190 | 0.377 | 0.438 | 87.5% / 62.5% |
| 431 | Fixed-rate exporter | 8/8 | 0.918 | 1.383 | 0.375 | 0.386 | 75% / 75% |
| 431 | Credit reweighted | 8/8 | 0.642 | 0.454 | 0.341 | 0.436 | 62.5% / 75% |
| 431 | Credit receipts delayed | 8/8 | 0.642 | 0.454 | 0.341 | 0.417 | 62.5% / 62.5% |
| 431 | One first release omitted | 7/8 | 0.736 | 0.447 | 0.319 | 0.439 | 71.4% / 57.1% |

## Interpretation and boundaries

- The naive methods use fixed recency or seasonal rules. The bridge fits an intercept and slope against one indicator.
  Ridge uses 21 standardized inputs and an intercept, trained on 18 late growth labels and 15 late inflation labels
  for both seeds. It includes credit values and observed counts from current and previous quarters. The controlled
  reweighting moved late inflation points by a mean absolute 0.234 pp at seed 275. Delaying credit receipts moved late
  growth points by 0.153 pp. Training windows, targets, and baseline forecasts were identical in these controls.
  These interventions show sensitivity to credit representation and availability. Several equations change at the
  synthetic cycle break, so the cause of the original deterioration remains unresolved.
- Lower complexity helped on several shifted growth cells. Relative performance varied by target and structure.
  For original shifted late inflation at seed 275, last available MAE was 0.309 pp and ridge MAE was 0.886 pp.
  For leveraged-importer inflation under the same seed, ridge MAE was 0.359 pp, last available was 0.660 pp and
  bridge was 0.889 pp. The study has no pooled winner.
- The default late fit has 11 calibration residuals per method and target in these replays. An eight-quarter cell
  changes observed coverage by 12.5 percentage points for each success or failure. The finite-sample rank describes
  the interval construction. Serial dependence and shifted conditions limit the interpretation of empirical coverage
  and contraction probabilities. A contraction turning point here means negative quarterly growth after observed
  nonnegative growth. Missing observations leave the transition unknown. At seed 275, original shifted late-growth
  ridge scored a Brier value of zero because all eight outcomes were nonnegative and all eight probabilities were
  zero. That cell provides no evidence about contraction detection. The leveraged importer had six contraction
  quarters, a Brier score of 0.271, and one late turning-point detection.
- The lab separates publication, receipt and reference periods. It uses receipt dates to cut predictor information
  and publication dates to identify targets that were already public at issuance. The simulated rebase preserves normalized rates by
  adjusting both index levels. The weight and seasonal adjustments are illustrative changes to released values. The
  ordered news, corrections and refit decomposition depends on its sequence and does not settle real provider
  methodologies or the GF-M19 and GF-M02 field questions tracked in [#158](https://github.com/GenerativeFinance/model/issues/158).

## Reproduce

```bash
uv run pytest -q tests/evaluation/test_macro_lab_independent.py tests/evaluation/test_macro_lab.py \
  tests/evaluation/test_forecast_reliability.py
uv run python tests/evaluation/benchmark_macro_independent.py --seed 275 431 --runs 3 \
  --output /tmp/gefi-macro-independent.json
```

Three runs produced the comparison digest `20a97888269df4a81d9c320421950c99a97fd1914ccae1a303bb6061131c89cd`.
Each run evaluated 6,144 registered method forecast slots across both economies. Median CPU was 6.974 s and wall
time was 6.984 s. The amortized CPU cost was 1.135 ms per slot on the shared Linux host, including fitting,
calibration, stress generation and development controls. The benchmark writes only the requested JSON report.

The GF-M01 product source blob was `8fa64ab8624cd1770943356f0c4d50118d8e1feb` at the model pin
`a81d26931d59006789e1157a0260df00c39da205`, the #275 reference revision
`cc38353703a7134e98afc50ff41cb3a9e31203db`, and the audited product main
`1b134dd59f1398e8264b7fb51e5cb3c15a38a809`. The bridge oracle and the pinned product matched three synthetic
contract calls, including a refusal for two training quarters.
[Pinned GF-M01 source](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/quant-engine/gefi_quant/macro_nowcast.py#L1-L23)

The authorized Drive folder was unreachable. GF-M01 qualification still requires authorized real publication vintages,
independently approved holdouts, and human review. Reverting the evaluator commit restores the earlier behavior and
requires no data migration.
