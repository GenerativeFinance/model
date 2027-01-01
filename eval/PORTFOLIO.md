# Independent financial portfolio evaluation

The public development suite checks eight financial operations against independently derived synthetic values. It scores
a structured claim on its numerical answer, financial unit, conclusion and calculation receipt. A failed calculation
withholds the answer. A correct number can still receive a wrong-interpretation verdict. The suite compares scripted
claims and labels every result `integration: mock`, `exposed_to_fix: true`, and `qualified: false`.

## Reproduce the report

```bash
uv run python -m gefi_model.evaluation.portfolio
uv run python -m gefi_model.evaluation.portfolio \
  --product /path/to/readonly/gefi.git \
  --catalogue-commit f12a5ee394c9de6ccee896e7d6b2ba2d35013789
uv run python tests/evaluation/benchmark_portfolio.py \
  --product /path/to/readonly/gefi.git \
  --catalogue-commit f12a5ee394c9de6ccee896e7d6b2ba2d35013789
```

The first command exercises the existing local reference implementations. The second runs the deterministic product
kernels from verified Git blobs at the locked product commit `a81d26931d59006789e1157a0260df00c39da205`. It reads the
catalogue and evidence register at the requested exact commit and compares declaration bytes with the lock. A detached
or bare read-only Git repository containing both revisions is sufficient. The module is included in the wheel and
can run from outside the source checkout. A numerical residual exits with status 1 and identifies the case and affected
fields. A missing product commit or blob fails before producing a passing report.

A product replay at 8 cases per family checked 64 of 64 against the pinned kernels. The structured reference controls
accepted 60 claims and correctly abstained on 4. Every intentional error was rejected or marked as unnecessary
abstention, including all 60 economically unsupported conclusions that carried the right numerical result. The public
64-case commitment is `b7773afc82fad87e0aa2c7259923b9059ca9395ca07be197c47f04a2b0403aef`. The pinned kernel replay and the
installed wheel produced the same report. The assessment digest is
`2b5824c06f359c08329e50f4bacd920cd9712712b16d52541a1c4370fb088703`.

Five 256-case replays measured 1.69 s median and 1.88 s p95 with local references, and 6.49 s median and 9.14 s p95 with
the pinned product kernels. Both paths recorded zero residuals and stable assessment digests within their own
replays. These are elapsed times on the shared Linux test host while the suite was running. The product path also
measures Git blob reads, process startup and catalogue loading. The five-run p95 is the slowest observed run.

| Family | Exact operation and version | Measured scope | Additional authoritative evidence needed |
| --- | --- | --- | --- |
| Corporate finance | GF-M31 `plan`, `startup-1.0.0` | Recognized revenue, receipts, receivables, income and cash bridge with delayed collections | Independently reconciled multi-period schedules and owner decisions for unresolved fields |
| Working capital | GF-M49 `period`, `working-capital-1.0.0` | Receivables, payables, inventory, cash, net working-capital movement, leap-year period, undefined DSO | Reviewed invoice-state rules and separate evidence for the schedule declaration that shares the version string |
| Cash runway | GF-M38 `runway`, `runway-1.0.0` | Opening cash less payments and the difference between reaching zero and falling strictly below it | Independently reviewed multi-period funding, hiring and actual cash outcomes |
| Portfolio risk | GF-M02 `portfolio`, `portfolio-optimiser-1.0.0` | Exact two-asset variance, weight sum and return under positive and negative covariance, mixed-currency refusal | Broader constraints, currencies, rebalance samples and settled risk output semantics |
| Valuation | GF-M32 `valuation`, `vc-valuation-1.0.0` | Enterprise-to-equity bridge, half-even rounding in JPY, absent implied values on zero equity | Independently audited cap tables and a separate evaluation for v1.1 |
| Market analysis | GF-M04 `snapshot`, `yield-curve-1.0.0` | Basis points to percent, a long-short maturity spread, inverted and upward curves, horizon-zero forward-implied identity | Authorized curve vintages, nonzero horizon checks and an independently defined forward comparison |
| Forecasting | GF-M01 `nowcast`, kernel labelled `macro-nowcast-1.0.0` | Exact affine bridge calculation, late revision excluded, interval withheld at insufficient sample size | Version declaration reconciliation, authorized holdouts across vintages and cycles, calibration and interval evidence |
| Scenarios | GF-M79 `comparison`, `scenario-comparison-1.0.0` | Percentage-point deltas and relative-change availability at positive, zero and negative baselines | Independently replayable scenario manifests, input lineage, comparability and uncertainty checks |

GF-M04's declaration gives the scope of its forward-implied curve. GF-M01's pinned kernel picks the latest release
visible as of the origin. Its v1.0 nowcast had no matching product declaration. Preserve that finding separately from
the factor bridge and newer nowcast versions. The current declaration bytes for the seven other tested operations match
the pin. The report retains the declaration filename as well as the version, which keeps the two GF-M49
operations separate. [GF-M04 declaration](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/quant-engine/declarations/yield-curve-1.0.0.json#L36-L41) · [GF-M01 vintage selection](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/quant-engine/gefi_quant/macro_nowcast.py#L57-L82)

The machine-readable matrix includes 92 public model definitions. For the 84 model definitions without an executed
slice in this run, four have existing locally registered evaluators and 80 need an authoritative contract and
independent cases for this matrix. Reported register evidence and measured coverage have separate fields. A current
declaration can change while retaining its version label. The matrix reports that drift and still attributes the old
measurement to the old pin. [Public catalogue](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/web/src/lib/m8/catalogue-definitions.json#L1) · [Evidence register](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/docs/financial/model-evidence-register.json#L1)

The scored slices leave the unresolved bookings, pending receipts, generated IDs, zero-amount invoice dates and ages,
portfolio constraint report and volatility, and remainder tie-break semantics visible but unscored. GF-M81 remains
held back for its failure on valid long-duration portfolios. The known forecast construction is synthetic and provides
no estimate of out-of-sample predictive accuracy. [Product semantics issue](https://github.com/GenerativeFinance/model/issues/158)

## Independent custodian handoff

1. Freeze the tested product commit, model version, operation, declaration, case commitment, exact model repository
   revision and runtime environment. Save the machine-readable matrix with the replay evidence.
2. Ask the product owner to confirm the scored units, rounding and semantic boundaries. Obtain version-correct rights
   and approved thresholds before any qualification run. Leave unresolved outputs unscored and unsupported versions
   disabled.
3. Build fresh protected cases and calculate expected values independently. Include positive, negative, boundary and
   abstention examples for each capability. Exclude these public fixtures from protected evaluation. Store private
   inputs, labels, canaries and keys outside GitHub. Follow the [independent custody procedure](CUSTODIAN.md).
4. Have an independent operator bind candidate answers before the custodian scores them. Retain the immutable evidence
   receipt and review disaggregated arithmetic, interpretation, evidence and abstention failures. Test for withdrawal
   and stale rights before relying on any result.
5. Seek independent adjudication of free-text explanations and competing mechanisms. This runner scores typed
   structured claims only. Publish redacted aggregate findings and retain unresolved requirements in the issue.

No authorized research files, protected labels, live models or live financial inputs were used. Qualification still
requires version-specific coverage, approved thresholds, current source rights, outside custody and independent review.
