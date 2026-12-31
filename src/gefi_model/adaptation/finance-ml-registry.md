# Reproducible finance trial registry

A `FinanceDataset` is a private metadata manifest. It binds a prediction task and target contract to a tenant, purpose,
decision clock, entity universe, aliases, data vintages, and dated folds. Raw and adjusted vintages have explicit source
parents. Each feature names its recipe, upstream inputs and feature parents, and any training fit. Each row names when
its features were available, when its target window ended, and when its label became usable. The registry stores
identities, digests and aggregate measurements. It stores neither row values nor model binaries.

`inspect_dataset` checks the existing `RightsState` for current training rights, and separately for redistribution when
requested. A data product can use two views frozen for different uses. The host resolves both to the same content
digest and supplies each view's rights independently. Preflight records the resulting rights digests and the earliest
expiry. A new review checks the source again. A decision and any released measurement history stop at the current
rights window. Invalidation by declared training or export subject uses a tenant-scoped index, while the existing
knowledge rights reader checks derived origins. Expired and otherwise unusable evidence stays in the audit history
without being returned as current evidence.

A frozen fold reserves separate training, model-selection and custody windows with an embargo. The manifest contains
training and selection rows, plus an opaque commitment to the custodian's final wave. It rejects a repeated instrument
under an alias, shared instrument, example or family across those splits, labels available after the next boundary,
future-fitted scaling and label sources hiding in feature parents. The existing `HoldoutGuard` checks protected
identities, families and digests. The registry does not ingest custody labels. This split policy is deliberately strict
about reusing instruments across partitions. Other policies need a separate approved protocol.

`FinanceRegistry` freezes the plan, records one preflight and one outcome per registered configuration, and verifies its
append-only database when reopened. Failed or interrupted attempts remain in the book. Costs are charged for failed
attempts as well as successes. The portfolio check receives the independent review for the exact dataset, two artifacts,
candidate and control evidence, attempt history and custody commitment. It rechecks rights after reading the review.
The rollback manifest pins the deterministic control to keep and the evidence to retire. `effective` is always false.

Numeric prediction and retrieval-assisted explanation use distinct plans and different candidate roles. The numeric
training switch stays disabled in the existing adaptation gate. The fixture classifier runs using only invented numbers.
A useful mock result gets a no-go, and the same no-go applies to incomplete attempts, stale inputs, ambiguous licences,
unverified final custody or unapproved thresholds. The GeFi GF-M71 contract likewise separates outer evaluation from
training-fit figures and labels its synthetic numerical checks accordingly.
[Product evaluator at `cc38353703a7134e98afc50ff41cb3a9e31203db`](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/boosted_alpha_evaluation.py#L1-L14)

## Offline replay

```bash
PYTHONPATH=tests:src uv run python tests/knowledge/benchmark_finance_ml.py
uv run pytest tests/knowledge/test_finance_ml.py tests/adaptation/test_portfolio.py tests/adaptation/test_trials.py
```

The two trials use a deterministic majority control and a threshold classifier fitted with rational arithmetic. In the
normal fixture, selection loss is 1/2 for the control and 0 for the classifier. In the reversal fixture it is 0 for the
control and 1/2 for the classifier. Both scores reproduce exactly. Each pair's synthetic artifacts total 27 bytes and
only their digests and sizes reach the registry. The failed configuration is preserved in each trial's attempt record.

In the shared-host run, build plus manifest hashing under the memory probe took 18.9 ms for 4 rows, 4.49 s for
1,004 rows, and 27.17 s for 5,004 rows. Traced peak memory was 150,480 bytes, 6,740,079 bytes, and 33,501,847
bytes respectively. The 5,004-row audit took 2.12 s. Every size made six rights reads, one training read and one
export read for each of three input vintages. Across the two four-row replays, score replay p95 was 0.066 ms.
Indexed affected-trial lookup p95 was 0.007 ms, and a fresh audit after the mocked withdrawal took 12.10 ms.
The benchmark includes fixed synthetic checks and shared test load. It measures neither paid training nor a live
rights service.

A report should include the frozen dataset, measured artifacts and cost, slice findings, and the no-go reasons.
Live data admission, independently controlled final evaluation, reviewed integrations with market observations and
forecasting, and permission to enable training remain open. To roll back, retain the pinned deterministic control and
stop serving the retired candidate's evidence. The registry itself changes no route.
