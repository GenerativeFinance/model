# Expanded synthetic macroeconomic laboratory

The v2 panel extends the [v1 laboratory](macro-laboratory.md) under [#275](https://github.com/GenerativeFinance/model/issues/275).
It registers four targets across three fictional economies, scores forecasts on the same calendar and records how
coverage changes with late inputs and already-published outcomes. Both versions use the existing forecast methods
and report `integration: mock` and `qualification: unavailable`.

## Reproduce from a clean wheel

Run from the model checkout with Python 3.12. The benchmark script runs from the scratch directory and imports the
installed wheel. The commands only use cached dependencies.

```bash
review=$(mktemp -d)
uv build --offline --wheel --out-dir "$review/wheel"
uv export --offline --locked --no-dev --no-emit-project --no-hashes --output-file "$review/requirements.txt"
uv venv --offline "$review/venv"
uv pip sync --offline --python "$review/venv/bin/python" "$review/requirements.txt"
uv pip install --offline --no-deps --python "$review/venv/bin/python" "$review"/wheel/*.whl
cp tests/evaluation/benchmark_macro_lab.py "$review/"
cd "$review"
venv/bin/python benchmark_macro_lab.py --runs 3 --output legacy.json
venv/bin/python benchmark_macro_lab.py --panel --runs 5 --output panel.json
venv/bin/python benchmark_macro_lab.py --panel --jobs-receipt-delay-days 21 --runs 5 --output delayed.json
venv/bin/python benchmark_macro_lab.py --panel --seed 276 --runs 3 --output alternate.json
```

| Configuration | Registered method forecasts | Canonical report SHA-256 |
| --- | ---: | --- |
| v1, seed 275 | 512 | `4a2bf0eca208b1b92816b757e50aa8150a7d07242f5b49e8edd12ba0437c83e4` |
| v2, seed 275 | 1,536 | `cbcf508e6c189ed9471e29557fc6c4aee93cf813f2d97376b2bfa556ea641440` |
| v2, seed 275, delayed held-out jobs inputs | 1,536 | `48ad541304dadc4c86cdf854ba056ce1a83cd45f255cf7b26f102bd6c61fbcde` |
| v2, seed 276 | 1,536 | `19ed2692d6b90a84fa15eb73a81e69f03a4852a134e4d8f7d63f312159e85a3e` |

The v2 report carries 384 score cells (including two target vintages) and one forecast ledger entry per economy,
target, quarter and origin. Each entry contains results for all four methods, including explicit refusal reasons.
Float quantities are serialized as eight-place decimal text. An independent Decimal calculation in the test suite
recomputes MAE, RMSE, interval scores and coverage-adjusted loss from the public ledger to within `0.00000010`.

On the shared Linux AMD EPYC 9V74 host with Python 3.12.14, five alternating seed-275 runs pinned to one logical
CPU measured 7.749 s median process CPU and 9.108 s wall time for the initial v2 wheel. The final wheel’s
source-clock lookup fast path measured 6.038 s CPU and 7.268 s wall time, about 22% less CPU for the same
digest and 3.93 ms per registered forecast. Both wheels used the same locked runtime dependencies. The final
wheel measured 6.000 s median CPU on the delay case and 6.389 s on seed 276 over three other runs.
Other repository checks were running on the shared host. These timings describe this synthetic benchmark.

## Information set and evaluation rules

| Series | Target and units | Monthly bridge input |
| --- | --- | --- |
| Growth | Quarter-average real output growth from the preceding quarter, percent | Activity growth |
| Inflation | CPI change from the same quarter end a year earlier, percent | Monthly price changes |
| Employment growth | Quarter-average employment growth from the preceding quarter, percent | Monthly employment growth |
| Policy rate | Quarter average of annual nominal policy rate levels, percent | Synthetic survey of the monthly policy rate |

Meridian supplies all training and calibration. Both Ridgetown and Port Amber are held out of both stages.
Port Amber combines 90% trade exposure with an 81% variable-rate corporate debt share and 22% fiscal space in
the simulator. The fit is frozen on January 1, 2045. Calibration uses first releases available at the start of
2048. Evaluation uses the same eight reference quarters and eight shifted quarters as v1. The ledger records
fit periods and calibration support by forecast horizon and method. The quarterly contraction estimate keeps
v1’s definition of negative GDP growth. This supplies a synthetic business-cycle indicator. Formal recession dating
requires independent definitions and data.

The early origin is the 21st day of the second month of each quarter. The late origin is the 16th day of the
following month. Each origin is at UTC midnight. A rights-checked source window can pass its exact publication
time or its conservative date-only publication boundary, its receipt time, its first usable time and the digest of
the reopened receipt to `Release.observed`. The latter clock includes admission or other restrictions imposed
upstream. A timestamp after midnight becomes available at the next daily origin. The lab rejects mismatched clocks
and keeps same-day vintages ordered by the original timestamp. Callers must reopen the receipt under current rights,
map units and reference periods explicitly, and pass input and target windows for their registered purposes.
`ObservationClock` carries a receipt identity. The host remains responsible for authorization and any post-run export.

All score cells keep the eight calendar quarters. Scored MAE, RMSE and interval metrics use their available evidence
and include support counts. For known, eligible outcomes, the synthetic selection loss caps absolute error at 2 pp
and divides by 2 pp. A method that withholds its forecast incurs the maximum loss of 1 in that cell. Unknown outcomes
and already-public targets have separate counts. They contribute no error and remain in the registered coverage
denominator. The policy-rate late origin therefore covers at most seven of the eight registered quarters in each
cycle of this fixture. Direction compares the forecast and actual to the same previous-quarter value available at
the original cutoff. The report includes both accuracy on scored directions and correct directions per eligible
quarter. It retains one-sided forecast support in paired comparisons and early-to-late stability.

## Matched results and sensitivity

Selected late, first-release comparisons for seed 275. Errors are in percentage points.

| Economy and cycle | Target | Last available MAE | Seasonal MAE | Bridge MAE | Ridge MAE | Shared quarters |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Meridian reference | Growth | 0.3860 | 0.8200 | 0.2785 | 0.2039 | 8 |
| Port Amber shifted | Growth | 0.4833 | 0.7757 | 0.2784 | 0.3767 | 8 |
| Ridgetown shifted | Inflation | 0.3088 | 0.7359 | 0.6681 | 0.7444 | 8 |
| Port Amber shifted | Employment growth | 0.1839 | 0.2645 | 0.1178 | 0.1820 | 8 |
| Port Amber shifted | Policy rate | 0.2131 | 0.3830 | 0.0239 | 0.1613 | 7 |

Simple methods had the lowest coverage-adjusted loss in 17 of 24 late first-release groups in both seeds 275 and
276. The bridge beat ridge on shifted growth in all three economies in seed 275. In Port Amber, its first-release
RMSE was 0.4051 pp, directional accuracy 87.5% and nominal 80% interval coverage 87.5%. Ridge measured 0.4454 pp,
62.5% and 37.5% respectively. Scoring the same forecasts on benchmark revisions moved the two MAEs to 0.2544
and 0.3801 pp. In shifted Ridgetown inflation, last available minimized error while predicting zero change, with
0/8 correct directions. Accuracy and calibration answer different questions from absolute error.

Delaying only the held-out economies’ monthly jobs receipts by 21 days leaves the outcomes,
training, calibration and scoring calendar identical. It changes 80 of 384 score cells. Ridgetown’s reference-cycle
late employment bridge MAE rises from 0.0917 to 0.1070 pp. The seasonal baseline remains at 0.0990 pp and
now leads on the registered selection loss. This stress changes both direct employment inputs and the lagged
multivariate inputs used by ridge in other targets.

The rate, fiscal, energy, exchange and external-demand paths use identical pre-shock history and disturbance draws.
Each path has full and half-strength impulses from January 2049. For seed 275, full and half rate shocks reduce
December closing cash in Port Amber by 3.690 and 1.855 fictional monetary units. In Ridgetown the same
parameters reduce it by 1.180 and 0.591 units. These calculations are conditional on the published simulation
equations and economy-specific assumptions. Closing cash is an internal scenario quantity with no mapping to the
unresolved product fields in [#158](https://github.com/GenerativeFinance/model/issues/158).

## Interface handoff and qualification

- Reopened the synthetic CPI receipt through `MarketStore.open` on Session 04’s exact head
  `8a99fe26b40c919e3ae9f6f0b7a23586c75fcbb`. The as-received windows selected first and corrected index vintages
  and passed the original public, received and usable timestamps to the wheel’s clock port. Eligibility starts
  at UTC midnight on March 12 and March 17, 2026 respectively. The latest target receipt has its own identity.
  CPI index values require an explicit transformation before entering the forecast lab as percent changes.
  [Session 04 PR #349](https://github.com/GenerativeFinance/model/pull/349)
- Traced Session 12’s synthetic policy-rate, energy and exchange mechanisms on exact head
  `2dbad62bbf1f5a4a582cc2df7cc87886667b67b4`. Reviewed policy-rate and energy paths returned conditional lag
  envelopes of 98–600 and 10–100 days. The exchange-to-cash-margin path was contested, with a 5–150-day
  envelope. All paths reported `causal_established: false`. Omitting the transmission assumptions made each path
  unknown. These results inform qualitative review. The simulator retains its own explicit coefficients.
  [Session 12 PR #357](https://github.com/GenerativeFinance/model/pull/357)
- Verified the read-only GeFi product bridge and transform rules at the pinned product revision
  `a81d26931d59006789e1157a0260df00c39da205` and at product main `f12a5ee394c9de6ccee896e7d6b2ba2d35013789`.
  Both revisions carry blob `8fa64ab8624cd1770943356f0c4d50118d8e1feb` for the nowcast implementation.
  The 17 product nowcast and boundary tests passed at the pinned revision.
  Employment growth in this panel differs from the product’s
  unemployment-rate input convention. The panel policy-rate target is experimental and has no GF-M01 product
  mapping. [Pinned product implementation](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/quant-engine/gefi_quant/macro_nowcast.py)

Eight quarters per cycle and a small, single-economy calibration set cannot establish an uncertainty guarantee
across economies or structural breaks. The data generator embeds the predictor relationships. A dynamic-factor
candidate would need longer mixed-frequency histories and independent calibration. Remaining qualification
requirements are accepted data and rights contracts, lawful historical tapes with known publication/receipt cutoffs,
preregistered out-of-time and cross-economy evaluation, and independent review of thresholds and results.
The lab has no live inference or production routing entry point.
