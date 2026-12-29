# Adapters for financial models

Each model enters the shared evaluation (`src/gefi_model/evaluation/capability.py`) through one adapter. All inputs are
invented. A pass means `verified_synthetic`: the calculation is right for the listed cases. **It qualifies nothing.**

## Who says what is right

| Model | First reference | Second derivation | Hand cases (all / by the second author) |
|---|---|---|---|
| GF-M31 startup plan | yes | yes | 12 / 10 |
| GF-M32 valuation | yes | yes | 16 / 12 |
| GF-M38 runway | yes | yes | 85 / 13 |
| GF-M49 period, forecast, collections | yes | yes | 77 / 33 |
| GF-M47 lease or buy | no | yes | 26 / 26 |
| GF-M19 liquidation | no | yes | 22 / 22 |
| GF-M02 portfolio choice | no | yes, and a proof of optimality | 26 / 26 |
| GF-M79 compared runs | no | yes | 21 / 21 |
| GF-M48 debt schedule | no | yes | 27 / 27 |
| GF-M81 expected credit loss, **held back** | no | yes | 44 / 44 |

The second derivations were written by separate AI agents. Each saw the published declarations, model notes and
numerical conventions of the pinned commit, and no code and no result. They used other methods than the first reference:
prefix sums in place of a journal, Horner's rule in place of discounting, a proof of optimality in place of a search.
**This is not the independent review that the issues ask for.** A person has not checked any expected value.

Nine hand values of three GF-M47 cases were corrected after the first run, because of a slip in one addition. The old
values and the reason stay in the case file. These nine are weaker evidence than the others.

An answer has to agree with every oracle, with each hand value, with the invariants, and with the known effect of each
change of the input. Where two oracles or a hand value differ, the case is `inconclusive`.

## The further models

Each input contract is the versioned declaration of the product at `a81d26931d59006789e1157a0260df00c39da205`. Money is
a whole number of minor units as text. Unknown and missing fields are refused.

### GF-M47, lease or buy, `lease-buy-1.0.0`

- **Input:** one currency, a regular grid of 1 to 120 periods, one rate per period, dated costs of both sides, deposit,
  refund, optional end of the lease, up to 30 other residuals.
- **Oracle:** all costs carried to the last date, then divided once. Exact fractions. One rounding, half to even.
- **Must hold:** present cost is the sum of the posted costs; the word (`lease`, `buy`, `equal`) follows the exact gap; at
  the break-even residual both sides cost the same.
- **Known effects:** the same payment today on both sides changes no gap; more residual lowers the cost of buying by its
  discounted amount.
- **Refused:** payments after the end, a refund above the deposit, a fee without an end, an irregular date, negative or
  too large amounts, tax or accounting policies.
- **Assumed:** without an early end the deposit comes back in the last period.

### GF-M19, liquidation, `liquidation-1.0.0`

- **Input:** opening cash, estate costs, up to 500 assets with recovery and date, up to 500 claims with rank and a mark
  for contested ones.
- **Oracle:** the pool flows down the ranks. Inside a rank, whole units first, then the largest remainders.
- **Must hold:** paid, reserved and left over add up to the estate; each claim is within one unit of its exact share; a
  contested claim is never paid.
- **Known effects:** turning `contested` moves no amount; a claim behind all others takes nothing; equal cash and cost cancel.
- **Refused:** repeated IDs, dates outside the estate, another policy. A claim without a rank blocks every payment.
- **Assumed:** cash points are the valuation date and each date with a sale. Legal priority is an input and is not judged.

### GF-M02, portfolio choice, `portfolio-optimiser-1.0.0`

- **Input:** two to four assets, returns, an exact covariance, bounds, up to two groups, an optional limit on turnover.
- **Oracle:** a certificate. It proves for the answer itself that it is feasible, optimal by the KKT conditions, and the
  smallest of several equal answers. A second exact solver gives the expected figures.
- **Known effects:** capital scales positions only; one return added to all assets changes no weight; more turnover is
  never worse.
- **Refused:** a covariance that is not symmetric or not positive semidefinite, other asset order, other currency.
  Limits that cannot be met give `infeasible`, not an error.
- **Assumed:** the volatility may differ from the root of the exact variance by one part in 2^50.
- **Not covered:** whether returns or covariance are right. That is a forecast, and nothing here measures it.

### GF-M79, two compared runs, `scenario-comparison-1.0.0`

- **Input:** two completed runs with the same period, currency and metrics, optional contributors and limits.
- **Oracle:** exact fractions from the decimal texts.
- **Must hold:** exact change and direction; no relative change for a baseline of zero or below; contributors and residual
  make up the change; each displayed number is the exact one, rounded half to even.
- **Known effects:** seen from the other run, every change has the other sign; the number of places changes no exact
  figure and no decision.
- **Refused:** runs of other periods, currencies or units, a run compared with itself. An unfinished run is blocked.
- **Assumed:** a value equal to its limit is inside it. Nothing here says that a contributor *caused* a change.

### GF-M48, debt schedule, `debt-1.0.0`

- **Input:** opening cash, a reserve, up to 20 loans with terms and quoted rates, up to 120 periods with operating cash,
  draws and repayments.
- **Oracle:** interest is counted day by day. All claims are laid end to end and cut where the cash ends.
- **Must hold:** each loan and the cash roll forward without a gap; fees, interest and principal are paid in the order of
  priority; the rate segments cover each period; what is still owed adds up by due date.
- **Known effects:** a quote that repeats the rate moves no amount; the order of a list means nothing; more cash never
  leaves a larger gap; without a sweep the swept cash stays.
- **Refused:** no quote at the start, a due date inside a period, an effective rate below zero, periods with a hole.
- **Not covered:** covenants, refinancing, fees for early repayment. The kernel does not calculate them.

### GF-M81, expected credit loss, `ecl-1.0.0`

- **Input:** CECL or IFRS 9, one to 16 scenarios with weights, exposures with amounts, default and loss rates for each
  period, earlier allowances.
- **Oracle:** Horner's rule from the last period, in whole numbers, divided once.
- **Must hold:** each allowance is its exact loss rounded once; scenarios add up with their weights; stages and total add
  up; every change since the last date is in the kind that it belongs to.
- **Known effects:** twice the exposure is twice the loss; a whole life is never less than a year; discounting never
  adds; without loss rates nothing is set aside.
- **Refused:** weights that do not add up to one, other curve lengths, fields of the other framework.
- **Not covered:** whether a default rate, a loss rate or an accounting policy is right. All of them are inputs.

**Held back.** The declaration allows 2,000 exposures of up to 1,200 periods. The kernel at the pinned commit stops on far
less, with a bare `ValueError`, without a code and without an answer. It writes each exact fraction as text, and Python
refuses to write a number of more than 4,300 digits. The total of a portfolio reaches that soon, because loans with
different interest rates share no denominator. Found by trying, with monthly periods over the whole life:

| Loans of | Rates in steps of an eighth of a percent from 4% | Rates such as 4.7513% |
|---|---|---|
| 30 years | fails from 4 loans | fails from 3 loans |
| 10 years | fails from 12 loans | fails from 6 loans |
| 5 years | fails from 24 loans | fails from 12 loans |
| 3 years | fails from 42 loans | fails from 20 loans |

CECL and IFRS 9 stage 2 fail at the same numbers. One single loan can fail too, from 607 periods in the runs made here.
No wrong figure was seen: the kernel answers rightly or not at all. With the limit lifted in a copy, all cases pass.
Until the product answers, or refuses with a code, the model stays in `HELD_BACK`: it runs when asked for by name and
gives no evidence. How to repair it is a decision of the product's owners.

GF-M41 was left out. No document of the pinned commit states a version for it.

## Where the documents are silent

These output fields are defined nowhere. They are not compared with the second derivation, and each report lists them
under `silent`.

| Model | Field | Two possible readings |
|---|---|---|
| GF-M31 | `periods.*.bookingsMinor` | new customers times price (the product), or everything invoiced |
| GF-M31 | `projection.pendingReceiptsMinor` | those of the cash engine alone (the product shows 0), or invoices due after the horizon |
| GF-M31 | IDs of generated invoices | `revenue_0` or another name |
| GF-M31, GF-M49 | dates and age of an invoice of zero | the date it would have had, or none |
| GF-M19 | who gets the last unit when two remainders are equal | order of the ID (the product), or order of the input |
| GF-M48 | a draw after the due date | denied and reported, or the whole input refused (the product). Not scored |
| GF-M48 | names and order of cash events, amounts of zero | the sums are compared, the rest is not |
| GF-M48 | `fundingStatus` when only an earlier period was short | any period (the product), or the last one |
| GF-M81 | reasons for a stage when several hold | their order, or the first only |
| GF-M81 | default rate over the life under CECL | the whole life (the product), or the forecast only |
| GF-M81 | a supplied stage 1 with many days past due | it stands (the product), or moves to 2. One hand case takes the first |
| GF-M02 | names and order of the constraint report | the content is proved, the names are not compared |

Most error codes are tied to no case in the documents either. There the oracle says only that the input must be refused.

For [#158](https://github.com/GenerativeFinance/model/issues/158), the product owner needs to confirm which of the
following are versioned output contracts and publish a definition for each field that is.

1. For GF-M31 bookings, do retained or reactivated customers count, and how do bookings relate to invoiced revenue?
2. For GF-M31 pending receipts, do invoices collectable after the horizon count? Supply a dated hand calculation for
   this field and for bookings.
3. Are GF-M31 generated invoice IDs stable across a replay or a revised scenario? Which rule defines the identifier?
4. For a zero-amount invoice in GF-M31 or GF-M49, which dates and age fields are populated?
5. In GF-M19, which equal-ranking creditor receives the last minor unit when remainders tie? Can the rule depend on
   input order?
6. In GF-M02, do clients rely on constraint names and order, and which labels and order are public?

The six questions remain open after reviewing the pinned declarations and the product documentation at
`3064ec1a6842230f95a79ec593969a9962658ffe`. Keep the affected checks in `SILENT` until the definitions are reviewed.

## Reproduce the venture pilot and forecast audit

Point `GEFI_MODEL_PRODUCT_REPO` at a read-only checkout of GeFi at `a81d26931d59006789e1157a0260df00c39da205`.
The venture pilot compares pinned GF-M31, GF-M32 and GF-M38 kernels with hand values and a separate reference
implementation. Money, currency, dates and statuses are exact. A one-minor-unit change to GF-M38 opening cash
changes the opening and closing cash comparisons. Equivalent fraction spellings are compared numerically in the
derivation adapters. The separate quant study uses the predeclared field limits in
[`cases/quant/tolerances.v1.json`](../cases/quant/tolerances.v1.json).
The GF-M32 midpoint cases check that 2.5 and 3.5 minor units round to 2 and 4, respectively, and that reported
pre-money plus investment still equals the rounded post-money.

```bash
uv run gefi-model eval venture compare
uv run gefi-model eval venture benchmark
uv run gefi-model eval studies runway --commit a81d26931d59006789e1157a0260df00c39da205
uv run pytest -q tests/evaluation/test_with_gefi.py
uv run python tests/evaluation/benchmark_forecast_audit.py
```

The pilot replay checks the entire manifest and every deterministic receipt, including when a component did not run
because its dependency refused. It stops comparisons involving a flow claimed by a component that does not post it.
A changed disclosure or scenario requires a fresh composition. Timing is excluded
from result identities. An evidence pack checks the copied kernel hashes against the selected product commit and
requires each experiment result to name its admitted version, including the declaration digest.

The forecast audit passes copied inputs to callbacks and validates every returned interval. Each challenge batch
holds one origin and at most eight requests. Calendar-gap sampling and paired-coverage rules continue to govern
verdicts. A missing target release is reported for every arm even when an arm abstains. The audit benchmark measures
the future audit alone, using a fixed seed and `last_value`. Its traced memory excludes the dataset and honest folds.

These are local product-kernel executions on synthetic cases. The evidence pack stays disabled pending GF-M38
dependency closure, scientific, security and rights evidence, independent reproduction, and approval. The five
opposing claims in the pinned register and the reviewed product revision ask different questions and keep both results.

## Assumptions of the second derivations

1. Costs, operating expense and hiring are paid on the last day of the month. A generated invoice is due on that day.
2. Retained customers are rounded for each cohort and month, half to even.
3. Cost of revenue is the rounded product of revenue and one minus the margin.
4. Several movements of one date form one point. Inflows and outflows are shown gross.
5. A zero flow still makes a point.
6. A hire is charged for the days inside the horizon.
7. Both runways start from the first month's operating cash, without equity.
8. The funding gap is the threshold less the lowest point, including the opening.
9. Fractions are compared as numbers. No document promises lowest terms.
10. The limit of 64 bits applies to each reported amount.

## Accept a new adapter

1. Its version is stated in a declaration of the pinned commit, and the hash of every kernel file is in `FURTHER`.
2. The oracle was written without the kernel. If not, name that in `contamination`. The evidence is then refused.
3. At least one hand value, one invariant, and one relation that applied to a case.
4. Generated inputs are valid and reach the hard cases. A test has to count both.
5. Every seeded fault is seen: `eval capability faults`.
6. `eval capability evidence` refuses nothing.

## Evidence

`eval capability evidence` binds the reports to the product commit, each kernel file, the cases and the oracles. It
refuses reports that are altered, incomplete, contaminated, disputed or from other code. Seed of the generated inputs:
`20261227`.
