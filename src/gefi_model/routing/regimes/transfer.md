# Regime calibration and transfer

The trailing feature plan supports an opt-in v2 lineage. It retains normalized return, drift, realized
volatility, drawdown, peer dispersion, relative volume, quoted spread and term spread. It adds two
fixed-point features.

| Feature | Observation boundary |
| --- | --- |
| Reference correlation | Trailing Pearson correlation, scaled to ±1,000,000 ppm. Each reference return covers the same close-to-close interval as the primary return. The complete window uses one distinct reference instrument and source digest. A missing, late, mismatched or constant reference yields a missing component. |
| Term-spread change | Current minus previous long-minus-short yield spread, converted from signed basis points to ppm. Both observations must be available by their own cutoff and carry the same declared curve convention. |

Each feature row commits to the appropriate trailing price and auxiliary snapshots. Older plans still
serialize without the optional feature declarations. Saved v1 candidates keep their original feature width.
A v2 scorer refuses a v1 feature vector. The fixture varies equity price scale, omits consolidated FX
volume, uses positive bond prices alongside negative companion yields, and introduces sparse quotes, an FX
volatility break and a term-structure shift. Reference moves are generated synthetic companions. A real feed
would need an authorized source, normalized interval, consistent roll convention and independently verified
curve identities.

## Fitting, calibration and transfer review

- The learned arms fit scaling and weights only on the learning window. Temperature selection sees the
  later calibration window. The calibrator excludes observations outside the training support bound and
  requires the declared minimum support in every class. A caller that overlaps learning and calibration
  clocks receives a stable refusal. Market and venue holdouts stay outside both fits.
- Weak labels stay in the data commitment and coverage denominators. They contribute no learning targets,
  calibration targets, scoring truth or transition counts. Label-dependent statistics show their trusted
  denominator. Consecutive trusted runs define paired blocks and transition delays. A weak label creates a
  break in this evaluation run while the scorer still receives each available observation.
- Brier and calibration error describe covered trusted labels. The paired Brier comparison uses only trusted
  slots with accepted probabilities from both arms. Paired correctness includes abstentions on trusted
  slots and uses four-row blocks within market, fold and contiguous calendar run. Intervals are descriptive
  and unadjusted. Coverage, per-class recall, low-confidence and distribution-shift abstentions, false
  transitions, missed transitions, and detected delays remain separately visible.
- The transfer assessment rejects a learned arm against the threshold control if held-out coverage declines,
  a sufficiently supported regime loses recall, or common-support Brier worsens. Unavailable class or paired
  support and intervals compatible with no correctness gain keep the control. Every market in the held-out
  venue is checked individually alongside the venue total and explicitly held-out market. A passing fixture
  assessment still carries no activation authority.

The forward filter uses the current emission and retained earlier state. It keeps weak-confidence emissions
in its causal state. The invariance regression replaces later marks and compares every issued earlier result.
The benchmark preserves threshold, persistence, regularized pooled and local fits, the forward filter, and the
constant and permuted-label controls.

## Reproduce the disabled evidence

From the repository root, set `OUT` to an output directory outside the checkout.

```bash
mkdir -p "$OUT"
uv run pytest -q tests/inference/test_market_regimes.py tests/inference/test_regime_transfer.py
PYTHONPATH=tests uv run python tests/inference/benchmark_market_regimes.py --transfer --length 360 > "$OUT/360.json"
PYTHONPATH=tests uv run python tests/inference/benchmark_market_regimes.py --transfer --length 720 > "$OUT/720.json"
jq '.report.transfer_assessment' "$OUT/720.json"
```

The two sizes provide 1,800 and 3,600 scheduled slots. The JSON includes the exact study and seed, dataset
and feature commitments, training and calibration commitments, candidate parameters, failed arms, subgroup
metrics, and a v1-feature ablation on the same tapes. The canonical report digest excludes measured timing.
The benchmark records study CPU and descriptor CPU separately, plus scoring p95, CPU per accepted row,
artifact size and memory. It estimates no monetary cost.

The pinned GeFi reference separates fit statistics from outer-test evaluation. Four existing INT-09
compatibility checks also ran against that exact revision. The private authorized research folder was
unavailable in this environment. This evidence is synthetic, and candidate artifacts remain disabled. A
custodian, independently approved data, labels and thresholds, and comparable routing evidence are still
required. Reverting the introducing commit removes this experiment without a data migration.
[Pinned GF-M71 evaluation](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/boosted_alpha_evaluation.py#L1-L46)

## Measured synthetic results

The larger run had 720 final-period opportunities, including 65 weak labels. The following statistics
use 655 trusted labels for accuracy and each arm's covered trusted labels for Brier and calibration.
Median delay describes detected transitions. The missed count preserves the rest.

| Arm | Balanced accuracy | Coverage | Brier | Calibration error | False / missed transitions | Median delay, bars |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Threshold | 54.53% | 82.78% | 0.5078 | 0.0389 | 46 / 23 | 2.5 |
| Persistence | 48.42% | 82.78% | 0.5893 | 0.1130 | 33 / 30 | 2 |
| Pooled L2 | 67.32% | 71.81% | 0.1146 | 0.1127 | 12 / 15 | 0 |
| Forward filter | 65.02% | 72.08% | 0.1357 | 0.1002 | 11 / 16 | 0 |

Relative to threshold, pooled coverage dropped from 63.89% to 31.25% on the sealed equity market and
from 50.00% to 28.47% on held-out FX. Volatile recall dropped from 60.47% to 23.26% on sealed equity
and from 59.09% to 38.64% on FX. The paired correctness intervals were [−37.50, −3.85] percentage
points for sealed equity and [−13.46, 9.62] for FX. Both learned arms retained the control under the
registered guard. The v1-feature ablation on the same tapes reached 67.78% pooled balanced accuracy
at the same 71.81% coverage. Its pooled Brier was 0.1099 and calibration error was 0.1183. These
results provide no consistent benefit from the additional features.

Linux x86-64, CPython 3.12.14. The 1,800-slot study used 2.58 s CPU and 42.76 MiB peak process RSS.
The 3,600-slot study used 5.50 s CPU and 56.12 MiB peak RSS, with 339 ms to extract descriptors in the
separate timed pass. Peak RSS includes the matched v1 ablation.

| Arm | Larger-run p95 scoring | CPU per accepted row | Serialized bytes |
| --- | ---: | ---: | ---: |
| Threshold | 4.64 µs | 5.11 µs | 168 |
| Persistence | 4.58 µs | 5.02 µs | 168 |
| Pooled L2 | 18.17 µs | 19.91 µs | 2,346 |
| Forward filter | 21.07 µs | 22.56 µs | 2,347 |

| Scheduled slots | Canonical evidence SHA-256 |
| ---: | --- |
| 1,800 | `425d819c2718521bad2afd478f0d29cb55110deba01d3e6cf06952ff601f5454` |
| 3,600 | `d3191cc61cd05684a9b41be9ce1ef33d9a729769577272f6f84c548ac6a38ddd` |
