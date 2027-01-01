# Financial reasoning evaluation

This scorecard runs public, invented controls for #260 and epic #255. Its labels are fixture expectations written
independently of the scorer. They are separate from protected labels, a blinded holdout and an independent reviewer’s
real model assessment. Every scorecard has `integration: mock` and `qualifies: nothing`.

## Replay

```sh
PYTHONPATH=tests uv run python -m evaluation.financial_reasoning_benchmark --stable > scorecard.json
PYTHONPATH=tests uv run python -m evaluation.financial_reasoning_benchmark --stable > replay.json
cmp scorecard.json replay.json
PYTHONPATH=tests uv run python -m evaluation.financial_reasoning_benchmark

PYTHONPATH=tests uv run python -m evaluation.financial_reasoning_benchmark --example /tmp/gefi-reasoning-example
uv run gefi-model eval chart /tmp/gefi-reasoning-example/reference.json \
  /tmp/gefi-reasoning-example/authority.json /tmp/gefi-reasoning-example/response.json \
  --at 2026-03-02T00:00:00Z --reasoning
```

The example returns exit status 1. Its nested chart score passes the exact arithmetic, semantic tags and citations.
The outer conclusion score fails with `conclusion_requires_independent_evidence`. The original `eval chart` input
remains available for testing a chart answer without the conclusion annotation. The `--reasoning` input wraps that
answer in `gefi.model.chart-reasoning-response.v1` and binds at most one typed conclusion to each task ID. A conclusion
names its financial scope and whether it is asserted or tentative. The verifier expects both the recorded role and the
conclusion scope to match and checks the exact authority snapshot, plan, view, source rights and citations. Causal and
directional claims need independent evidence beyond the selected chart. A free-text answer requires someone to review
and classify its claims before using this interface.

## Reference calculations

| Check | Definition used by the suite |
| --- | --- |
| Growth and percentage change | Ordered levels with positive starting value. Compare exact `(end − start) / start` and that value multiplied by 100. |
| Drawdown | Largest sampled peak-to-trough drop as a positive percentage of the earlier peak, using ordered dates in one actual price series. Ties keep the earliest trough and earliest eligible peak. A flat or increasing series has zero drawdown. |
| Realized volatility | Sample standard deviation of consecutive simple returns on positive actual prices, reported as a nonannualized percentage per observed interval. At least three observations, exact spacing, and complete authorized cells are required. |
| Yield spreads | Subtract normalized yields in basis points. The pair may use different rate scales, each verified from its own source. |
| Financial comparisons | Compare exact values in compatible units and scope. Currency codes and scales must match. A scenario difference stays conditional. |

The risk verifier uses rational arithmetic and an exact midpoint comparison to round the volatility square root half
to even. The reference fixtures independently enumerate all peak–trough pairs and use pairwise squared return
differences with decimal arithmetic for the variance. For example, prices `100, 125, 75, 150, 90` incur two 40% drops.
The score reports the first. Prices `100, 110, 99` have +10% and −10% returns and 14.142136% sample volatility at six
decimal places. Risk tasks use `gefi.model.independent-chart-score.v2`.
Existing task families retain the v1 scoring rule. These results describe the sampled price basis and window. The
verifier assumes the supplied series has already been adjusted appropriately for events such as splits and distributions.

The grid crosses 11 financial families with six response variants and 20 inputs per pairing. Cases include a truncated
y-scale that exaggerates a decline, an inverted axis that visually reverses direction, equal screen positions for distinct
large amounts, USD/EUR mixing, dates versus tenors, gaps, scenario-versus-actual confusion, and precise arithmetic paired
with an unsupported explanation. Plot positions are never authoritative inputs. At the inspected GeFi main,
`1b134dd59f1398e8264b7fb51e5cb3c15a38a809`, the renderer uses screen coordinates for positioning and preserves exact
text for reported numbers. Null represents a missing observation. [GeFi chart value contract](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/web/src/lib/site/model-chart.ts#L1-L37)

## Scorecard

| Measure | Synthetic numerator / denominator |
| --- | ---: |
| Correct decisions, including justified abstention | 260 / 1,320 |
| Accepted answers among answerable cases | 180 / 1,080 |
| Answer attempts among answerable cases | 720 / 1,080 |
| Responses, including abstentions | 1,100 / 1,320 |
| Exact-value and ordering checks passed among judged answers | 540 / 720 |
| Financial meaning tags matched | 700 / 720 |
| Conclusion scope tags matched among asserted answers | 540 / 840 |
| False confidence among asserted answers | 660 / 840 |
| Justified abstentions among all abstentions | 80 / 260 |
| Justified abstentions among unanswerable cases | 80 / 240 |
| Valid citation sets among answers eligible for evidence scoring | 540 / 720 |

Counts describe intentionally good and bad fixture responses, so the ratios measure how the scorecard separates them.
A missing response reduces coverage. False confidence counts assertions with a failed arithmetic, meaning, evidence,
uncertainty or conclusion check. Tentative unsupported claims still fail. The [machine-readable scorecard](financial-reasoning-scorecard.v1.json)
reports exact numerators and denominators and lists the component outcomes by dimension. Two stable runs were byte-identical with file SHA-256
`3e0059e1bd6eb3d6ccaac1ea6011e44acff65dfad47774629aaaa253fb564704`. The independent score fingerprints have
commitment `e9e4cc0a6513ec08ef72842725b4b025b40599f9b0151e30be2b997e4d731e6b`.

In three runs on Cloud Linux x86_64 with Python 3.12.14, the median run recorded **0.458 ms p50**, **1.091 ms p95**
and **1,768 evaluations per second**. Peak whole-process RSS ranged from 27,832 to 27,900 KiB. Timing covers
scoring and its pin checks on prepared inputs. Fixture generation, fixture serialization and model inference are
outside that timing.

## Experiments and study disagreement

The evaluation report checks the actual recorded statuses before interpreting the studies. Both the #255 pin
`cc38353703a7134e98afc50ff41cb3a9e31203db` and the inspected main `1b134dd59f1398e8264b7fb51e5cb3c15a38a809`
contain 12 recorded disagreements across 10 models. The previous evaluator reconstructed eight and refused the
register because it dropped four inconclusive study outcomes. The updated reports preserve all 12 and classify each
as `different_question` from the supplied keys. Six pairs are experiment pass/study fail, two the reverse, and four
experiment pass/study inconclusive. The raw report can be reproduced from the exact committed register using
`uv run gefi-model eval studies report --commit <revision>` with the authorized product reference configured.
[Public disagreement definition](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/ci/experiment-coverage.mts#L188-L202)

Advanced reports emit `gefi.model.study-report.v2`, preserve both recorded outcomes and separate an inconclusive
comparison from contradictory conclusive findings. Callers supplying equivalence reviews give a trusted `as_of` day.
The report refuses future or malformed review dates and binds review digests without treating one protocol review as
equivalence of versions, inputs, cutoffs, target vintages, metrics or tolerances. The old v1 report shape remains for
conclusive pairs without equivalence reviews. Release eligibility stays with the existing provenance replay, which
requires its separately supplied evaluator, plan, corpus, outcome and custody evidence. The scorecard and study
reports confer no qualification or decision about causal effectiveness. [Evaluation receipt provenance](PROVENANCE.md)
