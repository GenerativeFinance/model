# Model card: adaptation decision

Issue [#26](https://github.com/GenerativeFinance/model/issues/26) · 2026-12-24 · Decision `84b1e081c9717038f8f270f4422bc4636ecdb8e7e82f9a0280dd334e3cc84cd5`

**No-go.** There is no adapted model, and there is no basis yet for proposing one. Nothing was trained, no weights were
acquired and no paid computation was run.

| Item | State |
|---|---|
| Base model, tokenizer, runtime | Not chosen. Issue #10 selects them |
| Training data | None. No lesson is admitted, and no source has a verified training right |
| Adapter or tuned weights | None |
| Evaluation | `not_run` |
| Calibration | `not_run` |
| Cost | `unavailable` |
| Rollback | Tested on synthetic routes only |

## What is missing

| Prerequisite | Finding |
|---|---|
| `no_real_evidence` | There are no results from real runs. |
| `untrained_arms_not_measured` | Not every untrained arm was measured. |
| `evaluation_not_independent` | No receipt from an independent evaluator. |
| `plan_not_registered` | No experiment plan was fixed in advance. |
| `untrained_results_missing` | No paired results compare the untrained arms. |
| `residuals_not_measured` | The remaining errors have not been explained. |
| `dataset_not_admitted` | There is no dataset in which every record is verified and cleared for training. |
| `splits_not_disjoint` | The splits are not shown to be separate. |
| `licence_not_cleared` | The model licence is not cleared for derivative weights. |
| `cost_unknown` | There is no cost estimate. |

**Next useful measurement:** Run the untrained arms on real tasks with a pinned local model and an independent evaluator.

The decision is in [`experiments/adaptation/no-go.json`](../experiments/adaptation/no-go.json) and its evidence in
[`current-evidence.json`](../experiments/adaptation/current-evidence.json). A test checks that the gate still gives the
same answer for this evidence. [adaptation.md](adaptation.md) explains the gate.

## Specialist definitions

The product defines 92 financial models. `gefi-model specialist-library` writes a private page for each, with what is open
at the top. These pages describe definitions. **None is a qualified financial model**, and none has decided source rights.
Counts are in [`specialist-library.json`](../experiments/adaptation/specialist-library.json), and
[data-policy.md](data-policy.md#specialist-library) explains the run.

When a model is chosen, this card must also state its intended use, languages, known failures, licence and data sources.
