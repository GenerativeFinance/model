# Financial model adaptation review

Session 15 covers `src/gefi_model/adaptation`, `tests/adaptation`, and the finance-registry tests in
`tests/knowledge/test_finance_ml.py`. The [existing trial registry](finance-ml-registry.md) remains the source of dataset
identity, rights, forecast cutoffs, feature lineage, fold and custody commitments, attempted configurations, costs,
paired assessment and rollback. This work adds diagnosis and checks the actual private artifact bytes at review.
It applies to [#274](https://github.com/GenerativeFinance/model/issues/274),
[#26](https://github.com/GenerativeFinance/model/issues/26) and [#47](https://github.com/GenerativeFinance/model/issues/47).

## Independent diagnostic evidence

The evaluation host registers a check set for every task digest and one arm from the experiment. After running
the arm, it provides the evaluation outcome for every observed task and seed, plus the outcome of each registered
check. Checks cover retrieval, reasoning, classification, numerical interpretation and tool selection. Each check can
pass, fail or be unavailable. A missing run stays unavailable and a failed run with no failed check stays
unattributed. Multiple checks can fail on the same run. A reported pass with a failed check is inconsistent and
denied. The numerical checker remains an independent financial reference.

The trusted host resolves the receipt by digest through `read_receipt`. The receipt binds the plan, registered
checks, exact primary and probe observations, independently assigned evaluator, registration time, expiry and
integration type. The lookup must authenticate the evaluator and enforce the caller's right to see the receipt.
A hash enables exact comparison of evidence. Establishing who issued it still depends on the trusted host.
Individual scores, raw tasks and labels stay outside the adaptation report. Its `checks` and `runs` fields expose
aggregate counts. Its `remedies` field uses the existing paired ideal-prompt and exact-context probes. For example,
a failed retrieval check and a successful context probe support evaluating a retrieval repair. A failed
reasoning check alone supplies no basis to claim that training would remedy the failure.

An example from the 32-task synthetic replay has 96 registered runs, 84 failures and 12 passes. Of the 84
failures, 24 have no failed check. The other failures are balanced across the five checks, with 12 failures in
each category. Both prompt and exact-context probe arms fail the protected-preservation comparison. Restoring
the trial prompt recovers the exact original manifest digest.

## Artifact and release evidence

`FinanceRegistry.decide` accepts a host-owned `read_artifact(access, trial_digest, artifact_digest)` port for a
context-managed binary stream. The host opens immutable snapshots inside the entitled private store. The registry
verifies the selected control and candidate snapshots against the hashes and byte counts in the reviewed attempts.
It checks at most 64 MiB per artifact in 1 MiB chunks. It also checks for an extra byte after the declared length.
Missing, truncated, oversized, substituted or unauthorized artifacts hold the decision. An unbound or stale
review cannot cause a read. Authority and expiry are checked again after verification. A withdrawn input can
therefore prevent use even if the artifacts are intact.

Rollback remains an offline manifest that pins the deterministic control to keep and the candidate to retire.
A review decision never changes a live route. `effective` stays false, and rolling back a prompt trial requires the
expected exact post-trial state. Evidence replays after source withdrawal must use the existing registry invalidation
and authority checks. No database or persisted schema migration is required.

## Decision register

| Candidate | Disposition | Observation |
| --- | --- | --- |
| Deterministic calculations and tool routing | Retain | Numerical and tool checks remain independently scored. The protected-loss stop rule holds even if another task improves. |
| Ideal-prompt probe | Stop on synthetic protected regression | The synthetic intervention fixes one failure family and loses previously correct protected tasks. It supplies a debugging lead. |
| Exact-context probe and retrieval-assisted explanation | Stop the protected-regression probe. Retain the current route pending verified retrieval evaluation. | In Session 05's separate 1,000-case development replay, retrieval adds 80 accepted answers over tools and the specialist adds 0 over retrieval. |
| Small threshold classifier | No-go | Selection loss is 0 versus the deterministic majority's 1/2 on one fixture. In the reversal the losses switch to 1/2 versus 0. Both attempts remain in the private trial history with the failed configuration. |
| Pattern or regime learner | No-go | The shifted pattern replay has 4 Brier improvements in 16 candidate comparisons and 0 positive relative net intervals. The regime study explicitly retains the control and disables its candidates. |
| Forecast model change | No-go | Simpler methods lead in 17 of 24 late first-release groups in the seed-275 synthetic panel. Forecast targets and publication vintages stay distinct from model-training labels. |
| LoRA or QLoRA | Blocked before experiment | No approved weight artifact, derivative-licence decision, production fitting rights, persistent independently verified residuals, fresh protected wave or reviewed cost and resource budget was supplied. |

A LoRA or QLoRA comparison would need the same pinned model and tokenizer in both arms, one approved adapter
configuration, frozen rights-checked splits, a fixed seed and budget, and independent loss and protected-task
checks including prior capabilities. A QLoRA run would also need a preregistered quantized control so that any
difference can be assigned to the adapter. The existing adaptation gate remains the decision point for whether
to propose that experiment. No adapter was fitted and no runtime capability is qualified.

The read-only GF-M71 product evaluator has the same blob `8f752e0f36287c570d6ec2fa98bac5bff3c0d125` at
`cc38353703a7134e98afc50ff41cb3a9e31203db` and product main `f12a5ee394c9de6ccee896e7d6b2ba2d35013789`.
It distinguishes training-fit and outer-fold results. [Product evaluator](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/services/quant-engine/gefi_quant/boosted_alpha_evaluation.py#L1-L45)
The 23 product alpha and outer-evaluation tests passed at the model repository's pinned GeFi revision
`a81d26931d59006789e1157a0260df00c39da205`, whose evaluator has the same blob.

## Replay

From the checkout, using the repository's locked dependencies:

```bash
PYTHONPATH=tests uv run python -m adaptation.benchmark_finance_adaptation --repeats 5
uv run pytest -q tests/adaptation tests/knowledge/test_finance_ml.py
```

Append `--reports EVALUATION_JSON PATTERNS_JSON REGIMES_JSON FORECASTS_JSON` to consume the four source
reports as read-only synthetic research context. The script records their SHA-256 values and keeps their
denominators separate. It extracts neither holdout labels nor training data. The [evidence register](../../../experiments/adaptation/session15-evidence.json)
records which inputs and results were observed in the offline replay. Review open PRs at the pinned commits
before treating their interfaces as accepted. None of these reports grants training or release authority.

The clean-wheel CPU comparison used CPython 3.12.14 on the shared Linux host and five alternating runs of
512 tasks with three seeds. The earlier diagnostic implementation rehashed the plan in each family. Computing
the same plan digest once per residual report reduced median process CPU from 2,690.274 ms to 631.824 ms
and median wall time from 3,127.102 ms to 775.487 ms. Both wheels produced the same diagnostic report digest.
The final source replay used about 0.27 MiB of traced allocation for 96 runs and 4.83 MiB for 1,536 runs.
These are costs of the local diagnostics and registry rehearsal.

The 1,000-case development replay ran independently at Session 05 head
`69d8f0aec7a6f96bb5f166da857b4fa6f89de5ce`. Sessions 10 and 11 supplied their recorded merged replays.
The handoff rehashed both Session 11 fold artifacts and rejected an altered training boundary even with an updated
outer report hash.
Session 14 supplied the v2 panel from its draft head. The evidence register distinguishes all four source
revisions and their mock results. [Session 05](https://github.com/GenerativeFinance/model/pull/350) ·
[Session 10](https://github.com/GenerativeFinance/model/pull/355) ·
[Session 11](https://github.com/GenerativeFinance/model/pull/356) ·
[Session 14](https://github.com/GenerativeFinance/model/pull/359)
