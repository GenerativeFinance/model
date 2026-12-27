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
| GF-M02 | names and order of the constraint report | the content is proved, the names are not compared |

Most error codes are tied to no case in the documents either. There the oracle says only that the input must be refused.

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
