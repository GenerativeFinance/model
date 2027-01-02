# Held-out market-regime research

This offline study extends #270 with the same five public synthetic tapes. It investigates
descriptive market states. The fixture commits to an episode label and its publication clock.
It contains sparse quotes, missing FX volume, scale changes, a proxy-curve shift and a large FX
volatility break. The experiment evaluates every eligible slot, including missing and abstained
slots. Weak labels contribute to coverage and are excluded from fitting and truth-dependent scores.
[Issue #270](https://github.com/GenerativeFinance/model/issues/270) · [Previous transfer study](transfer.md)

## Matched comparisons

Use the `research` field of the existing study manifest to declare `embargo_slots`, an optional
`held_asset` family and a known synthetic `stress_start` inside the last evaluation fold. A study
with this field emits `gefi.model.regime-study-report.v2`. Old manifests and reports preserve the v1
wire format and report digest.

- The embargo drops at least one full trailing window from the end of both fitting phases.
  The last retained training observation precedes the earliest price used by validation, and the
  last retained validation observation precedes the earliest price used by evaluation. Labels
  must be available by their shortened phase's cutoff. Both fitting phases exclude held markets,
  venues and any declared asset family. The final time fold evaluates these holdouts. The equity
  family study fits on rates and commodities only because the FX venue is also held out.
- The all-feature L2 model uses the existing trailing features for drift, volatility, drawdown,
  dispersion, volume, liquidity, correlation and term structure. The price-only comparison fixes
  return, absolute drift, realized volatility and drawdown before fitting. It uses the same L2
  settings, confidence threshold and standardized price support bound. Its forward-filter variant
  uses only current and previously issued emissions. Feature interpretation comes from the
  recorded scaler and coefficients.
- The price-only tree searches fifteen training quantiles per feature, with a minimum leaf size
  from the study settings. It compares depths 1, 2 and 3 and the four declared temperatures on
  validation Brier score. Ties prefer shallower trees and temperatures closer to 1. Tree splits
  use training rows only. Leaf class counts and split thresholds explain the result. The tree
  enforces the same price support and confidence gates as price-only L2.
- Reports attribute the full-feature support refusals to price features, auxiliary features or both.
  Per-feature counts can overlap. They report balanced accuracy, macro-F1 and per-class recall
  against all trusted labels. Calibration error and Brier score cover only accepted trusted rows.
  Paired comparisons report common-support Brier separately and count abstentions in correctness.
  Four-bar block intervals are descriptive. A lower covered-row Brier alone cannot justify a
  coverage loss. Transfer checks assess each held market, venue, declared family and affected
  stress slice.

The split clock is compatible with the fitting and outer-test separation in the pinned GeFi GF-M71
evaluation reference. The benchmark reads synthetic point-in-time inputs and does not invoke that
product calculation. [Pinned GeFi source](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/boosted_alpha_evaluation.py#L1-L46)

## Reproduction

Run from the model repository. Use a private output directory.

```bash
export OUT="$(mktemp -d)"
uv run pytest -q tests/inference/test_market_regimes.py tests/inference/test_regime_transfer.py tests/inference/test_regime_research.py
PYTHONPATH=tests uv run python tests/inference/benchmark_market_regimes.py --research market --length 720 > "$OUT/market.json"
PYTHONPATH=tests uv run python tests/inference/benchmark_market_regimes.py --research equity_family --length 720 > "$OUT/family.json"
jq '.report.transfer_assessment' "$OUT/family.json"
```

For wheel conformance, build and install into a fresh environment. Copy only the two public
fixture scripts to the replay directory. Imports resolve to the installed package and the staged
fixture scripts.

```bash
uv build --wheel --out-dir "$OUT/dist"
uv venv "$OUT/clean"
uv pip install --python "$OUT/clean/bin/python" "$OUT"/dist/*.whl
mkdir -p "$OUT/replay/inference"
cp tests/inference/{benchmark_market_regimes,regime_cases}.py "$OUT/replay/inference/"
(
    cd "$OUT/replay"
    env -u PYTHONPATH ../clean/bin/python -m inference.benchmark_market_regimes --research market --length 720 > "$OUT/wheel-market.json"
    env -u PYTHONPATH ../clean/bin/python -m inference.benchmark_market_regimes --research equity_family --length 720 > "$OUT/wheel-family.json"
)
```

## Results on 3,600 synthetic slots

All rows in this table use the same eight-slot embargo. For each arm, cells show coverage and
balanced accuracy. The whole-family rows hold out both equity markets and the FX venue.

| Cohort | Threshold | All-feature L2 | Price-only tree |
| --- | ---: | ---: | ---: |
| Sealed equity, named-market study | 63.89% / 48.19% | 31.25% / 30.48% | 63.89% / 54.12% |
| Held FX, named-market study | 50.00% / 26.57% | 28.47% / 26.57% | 28.47% / 17.48% |
| Held equity family | 81.94% / 55.79% | 66.32% / 62.19% | 75.35% / 64.49% |
| Held FX, whole-family study | 50.00% / 26.57% | 28.47% / 26.57% | 27.78% / 18.99% |
| Final time fold, whole-family study | 82.78% / 54.53% | 72.22% / 67.32% | 74.03% / 63.36% |

In the named-market comparison all 42 equity distribution-shift refusals involved the proxy term
spread, without a price support breach. On FX, all 31 refusals involved realized volatility.
Sixteen also involved reference correlation. During the FX break each pooled candidate and the tree accepted only
one of 72 slots and misclassified it. The price guard therefore stays in place. The tree gained
32.64 percentage points of equity coverage over the full L2 model in the named-market study.
Its paired correctness interval versus L2 there was [7.69, 38.46] percentage points. For the
whole equity family, the coverage gain was 9.03 points and the paired interval was [−7.21, 13.94].
The tree's final-fold macro-F1 was 73.08% versus 78.05% for L2 in that study. Its covered-row
calibration error was 0.0273 versus 0.1060 for L2, while covered-row Brier was 0.1977 versus 0.1193.
The separate FX result and the unresolved family interval keep every learned arm disabled.

The wheel run used CPython 3.12.14 on Linux x86-64. The named-market study used 13.44 CPU seconds
under shared load. Peak process RSS for the complete benchmark was 52.66 MiB. Per-arm timings below cover only scoring
precomputed held-period descriptors. Serialization measures each arm's fitted parameters or
artifact. CPU per accepted row includes local scoring for the refusals in that arm. It carries no
currency estimate and does not price an independently verified task.

| Arm | Accepted of 720 | Scoring p95 | CPU per accepted row | Serialized bytes |
| --- | ---: | ---: | ---: | ---: |
| Threshold | 596 | 4.73 µs | 5.36 µs | 168 |
| All-feature L2 | 517 | 24.24 µs | 29.22 µs | 2,342 |
| Price-only L2 | 519 | 22.23 µs | 24.11 µs | 1,315 |
| Price-only forward filter | 524 | 60.57 µs | 63.29 µs | 1,315 |
| Price-only tree | 565 | 12.08 µs | 24.29 µs | 1,035 |

| 720-slot replay per market | Canonical evidence SHA-256 |
| --- | --- |
| Legacy transfer, before and after | `d3191cc61cd05684a9b41be9ce1ef33d9a729769577272f6f84c548ac6a38ddd` |
| Named market and venue | `3e275f0c74440b9281788e4173c938e43ca8001938c11a26f5ed5178cdb6cc06` |
| Equity family and FX venue | `090c19c9dc2a16e6a6d9dcd4c3f1aaa21c9575676da328c54ec3ab6337a88fcc` |

## Candidate registry handoff

The report's `research_receipt` has the versioned format `gefi.model.regime-research-receipt.v1`.
It commits to the source tape and label digests, study, predictions, and each fold's admitted
training and validation rows. It retains all tree trials, the selected settings, feature
lineage, fitted artifact data, and canonical per-fold artifact hash. A fold with insufficient
support records that explicitly. The outer benchmark envelope measures local resource use. It
keeps timers outside the evidence digest.

Session 15 can use the receipt to reconcile an experiment with [the finance ML registry](../../adaptation/finance-ml-registry.md)
under [#274](https://github.com/GenerativeFinance/model/issues/274). Registry admission remains
`unavailable`. It requires an authorized point-in-time dataset, approved label criteria,
production training and evaluation rights, held-family custody, preregistered thresholds and
independent review. Comparable routed-task evidence is also required by
[#117](https://github.com/GenerativeFinance/model/issues/117). No approved real market tape or
verified label set was available for this run. All results are mock and all candidates remain
disabled. Reverting the introducing commit removes the opt-in study without a state migration.
