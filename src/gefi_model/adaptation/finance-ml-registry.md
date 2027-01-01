# Reproducible finance trial registry

A `FinanceDataset` is a private metadata manifest. It binds a prediction task and target contract to a tenant, purpose,
decision clock, entity universe, aliases, data vintages, and dated folds. Raw and adjusted vintages have explicit source
parents. Each feature names its recipe, upstream inputs and feature parents, and any training fit. Each row names when
its features were available, when its target window ended, and when its label became usable. The registry stores
identities, digests and aggregate measurements. Keep row values and model binaries in their authorized private stores.

`inspect_dataset` checks `RightsState` for training rights on numeric studies and retrieval rights on explanation
studies. Redistribution needs its own grant when requested. A data product can use two views frozen for different uses.
The host independently resolves the grants and checks that both views have the same content digest. Preflight records
rights receipts, an authority snapshot and the earliest expiry. The authority snapshot omits check timestamps.
Review and history recheck the original authority and current inputs. A replacement grant cannot release attempts made
under another grant, even when the data bytes are identical. Audit heads cover whole source stores, so an unrelated
write can require a new trial under this conservative policy. Invalidation by declared input or export subject uses a
tenant-scoped index, while the existing knowledge rights reader checks derived origins. Expired and otherwise unusable
evidence stays in the private audit history.

A frozen fold reserves separate training, model-selection and custody windows with an embargo. The manifest contains
training and selection rows, plus an opaque commitment to the custodian's final wave. It rejects a repeated instrument
under an alias, shared instrument, example or family across those splits, labels available after the next boundary,
future-fitted scaling and label sources hiding in feature parents or under a second name for the same content digest.
A fit declared with `uses_targets` requires every training label to be available at fit time. The existing
`HoldoutGuard` checks protected identities, families and digests. The registry does not ingest custody labels. This split
policy is deliberately strict about reusing instruments across partitions. Other policies need a separate approved protocol.

`FinanceRegistry` freezes the plan, records one preflight and one outcome per registered configuration, and verifies its
append-only database when reopened. Failed or interrupted attempts remain in the book and count toward the budget. The
portfolio gate receives independent review of the exact dataset, two artifacts, candidate and control evidence, attempt
history and custody commitment. Bind the exact limits digest when registering the plan with `portfolio_limits`.

The trusted host supplies `read_methodology(access, plan_id)`, which resolves the *current* methodology for the trial's
research line. `methodology_digest(dataset, plan)` identifies the target contract, named feature recipes, independent
evaluation protocol and portfolio limits. Changed or unavailable methodology blocks a proposal and withholds live
measurement history. The registry rechecks methodology and rights after reading the independent review. Mock history
can be replayed offline without a methodology service. Older plans remain readable by their original IDs. Use a new
plan for evidence that lacks the authority binding or preregistered limits.

Each paired result must name the registered deterministic comparison, including the comparisons used to check harm
outside the target domain. Account for all development costs in both arms. A finance trial can propose a change only
for its own domain. The rollback manifest pins the deterministic control to keep and the evidence to retire.
`effective` is always false.

Use the deterministic control when the task is an exact calculation or the candidate gain fails the preregistered margin.
Missing sources for a supported explanation are a candidate for retrieval. First compare lexical retrieval with the
control. Graph search and reranking need a separately reviewed comparison against simpler retrieval arms. A numeric
classifier needs held-out improvement, including where decision conditions change. Adapter training still requires the
existing adaptation gate and authority to fit. A favorable selection score provides no such authority. The GeFi GF-M71
contract separates outer evaluation from training-fit figures and labels its synthetic numerical checks accordingly.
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

In the shared Linux run, build plus manifest hashing under the memory probe took 36 ms for 4 rows, 1.86 s for
1,004 rows and 7.08 s for 5,004 rows. Traced peak memory was 150,380 bytes, 6,741,542 bytes and 33,501,007 bytes.
The 5,004-row audit took 274 ms. Every size made six rights reads, one training read and one export read for each of
three input vintages. Across the two trials, p95 was 8.31 ms for history, 9.99 ms for the full review decision and
0.008 ms for indexed affected-trial lookup. The history check withheld the withdrawn trial in 4.18 ms. Measurements
covered 40 history reads, 40 decisions and 100 indexed lookups. The repeated decisions produced identical digests
and a `no_go` in both scenarios. These timings use in-memory mock rights and no paid training or live service.

A report should include the frozen dataset, measured artifacts and cost, slice findings, and the no-go reasons.
Live data admission, independently controlled final evaluation, reviewed integrations with market observations and
forecasting, and permission to enable training remain open. To roll back, retain the pinned deterministic control and
stop serving the retired candidate's evidence. The registry itself changes no route.
