# Economic knowledge and sector accounts

The installed Python package exposes two versioned, mock-only contracts. Parse JSON with
`EconomyAccounts.model_validate_json` or `EconomicGraph.model_validate_json` and serialize with
`to_wire()`. The examples, profiles, assumptions, and measurements here are synthetic.

| Contract or field | Meaning |
| --- | --- |
| `EconomyAccounts` | One economy, currency and period. Households, firms, banks, central bank, government and the external sector each report gross positions. An optional investor sector reports its own positions when present. |
| `Flow` | Directed payment for production, consumption, investment, imports, exports, wages, taxes, subsidy, transfer or interest. Production is recorded separately as sector output, intermediate consumption and operating surplus. |
| `Balance` | Opening and closing assets or liabilities, transactions, valuation and other volume changes, by sector and matched instrument. |
| `CreditEvent` | Loan principal origination or repayment with mirrored loan and deposit positions for borrower and lender. Interest remains a separate income flow. |
| `Quantity` | Exact decimal or fraction with unit, geography, reference period, stock/flow/index/rate basis, nominal or anchored real value, aggregate/per-capita scale, seasonal adjustment and additivity. |
| `Indicator` | Economic concept with sector, geography, unit, nominal/real basis and timing. For example, employment is a position, credit creation is a flow and inflation requires a stated growth convention. |
| `Relationship` | Directed definition, accounting identity, empirical estimate, correlation, proposed mechanism or hypothesis. Each relationship binds endpoint dimensions and a revision window. Non-accounting claims list conditions, possible signs, lags, alternatives and counterexamples. |
| `Evidence` | Source revision and digest, geography, publication or knowledge time, validity and locator. The trusted caller supplies the currently reviewed source identities separately. |
| `ProfileLink` | Model and exact version, profile digest and intended use. The supplied profile must match a separately reviewed digest. |

## Worked accounts

Call `reconcile(economy)` on a validated workbook. It calculates expenditure, output and income GDP,
net saving, net lending, instrument counterparties and the opening-to-closing bridges. Product taxes net of
subsidies enter GDP once. Wages paid by external producers affect household income and saving. Transfers and
interest affect sector saving, while valuation and other volume
changes affect stocks. Differences remain in the returned `residuals` by identity or position.

| Fictional case | Expenditure calculation | GDP on all three bases | Household net lending | Credit and valuation |
| --- | --- | --- | --- | --- |
| Island | 60 consumption + 10 investment + 20 exports − 10 imports | 80 USD | −5 USD | Banks originate 10. Two matched positions gain 2 through valuation. |
| Mainland | 44 consumption + 16 investment + 6 exports − 22 imports | 44 EUR | 3 EUR | Firms repay 4. Government net borrowing is 71 EUR. |

Reclassifying a 5-unit Island transfer as consumption produces expenditure GDP of 85 and a 5-unit
residual against the other two bases. Removing the Island firm's valuation without changing its closing
stock produces a 2-unit bridge residual. Substituting 2 units of other volume change for valuation on one side of a
matched instrument leaves the closing stock unchanged. It now reports separate counterparty valuation and
volume residuals. Matched instruments use one reconciled valuation convention. The workbook is a simplified sector and settlement ledger.
Production, transactions and counterparties require supplied evidence in a real implementation, and the
ledger omits a full sequence of SNA accounts, domestic subsectors, in-kind payments and external valuation detail.

Use `real_value` with compatible deflator observations and an explicit base period. A nominal aggregate
rising from 100 to 110 while the index moves from 100 to 125 falls to 88 in base-period units.
`annualize` compounds a quarterly ratio of 1/10 to 4641/10000. `additive_total` rejects mixed dimensions
and chain-linked amounts. `open_economic_value` reopens a #258 as-received receipt with current source
rights and preserves the release period, vintage, publication, receipt and admission clocks.
`convert_currency` uses an approved same-date FX close for a nominal position or level. One close cannot
translate a period flow. Currency conversion and deflation are distinct operations.

## Worked policy path

Construct `Transmission(graph)` once and pass the as-of time, the currently reviewed source identities
and the conditions actually asserted for that scenario to `trace`.

| Proposed step | Synthetic lag | Condition and counterexample |
| --- | --- | --- |
| Policy rate → funding cost | 1–15 days | Funding reprices. Fixed-rate funding can reprice more slowly. |
| Funding cost → lending conditions | 7–45 days | Capital buffers matter. Banks can absorb the funding cost in margins. |
| Lending conditions → demand | 30–180 days | Spending is credit-sensitive. Cash-funded households may keep spending. |
| Demand → inflation | 60–360 days | A supply shock is absent. Supply shocks can raise prices as demand falls. |

The trace retains the relationship type and its supporting references. A missing, mismatched, expired
or unreviewed source, or an unmet condition, makes the relationship unknown. Several supported
relationships leave causal identification unverified. Tracing is bounded by hop, edge and path budgets
and reports truncation. Accounting identities and definitions cannot enter a transmission path.
`validate_profiles` records synthetic identity bindings for GF-M01, GF-M04, GF-M49 and GF-M55.
Production revisions, inference and policy recommendations require their own evidence and authorization.

## Shock scenarios and competing evidence

The graph fixtures add fiscal, trade and exchange-rate, energy and bank-credit hypotheses to the
monetary path. They attach conditions to each relationship. For example, a weaker domestic currency can
increase import costs on unhedged foreign-currency invoices. Cash margins may fall if selling prices
are fixed. A separate hedging study in the fixture is counterevidence for the first step. Both
references and their roles appear in the report. An expired edge provides no source hints.

| Hypothesis in the fixture | Target | Cumulative lag envelope | Evidence status with the declared conditions |
| --- | --- | ---: | --- |
| Policy rate via bank funding, credit standards and demand | Inflation | 98–600 days | Documented |
| Income tax and liquidity-constrained spending | Demand | 20–90 days | Documented |
| Exchange rate via unhedged import costs and fixed selling prices | Cash margin | 5–150 days | Contested |
| Fuel prices and marginal energy costs | Inflation | 10–100 days | Documented |
| Bank credit supply and credit-constrained spending | Demand | 20–180 days | Documented |

Supply-side responses, hedges, pricing responses and saving are alternatives in the fixture.
`horizon_days` filters paths whose summed minimum lag is too long. The upper endpoint remains visible.
The interval describes the declared assumptions and carries no probability estimate.
A mechanism or hypothesis cycle must include a positive minimum lag. Traversal returns simple paths
through lagged feedback structures. It does not evaluate recurrence or assign causal identification.

`path_sha256` binds the visited indicator and relationship revisions, validity, missing conditions
and source identities admitted on each side. Withdrawing one publication suppresses that source
on the next trace. A path that depended on it gets a different digest. Paths independent of the
withdrawal keep their identities. The graph accepts the reviewed identity map supplied for each
query. A caller must obtain that map from current authority before tracing.

### Retrieval handoff

For Session 13, `trace_evidence_hints(report)` projects the source reference and stance for each
applicable relationship. `source_id`, `revision` and `sha256` match the retrieval
`SourcePin` field names. `locator` and `known_at` preserve the evidence anchor and cutoff.
`relationship` identifies the graph claim. `stance` is `supports` or `opposes`.
A result can include opposition even when supporting evidence is missing. The same pinned passage cannot appear twice on one relationship under different IDs. Paths with unmet conditions
do not submit hints for the corresponding links. The consumer must apply its own scope, as-of, source
authority and passage checks when it opens a pin. Use the role as a retrieval hint and retain qualifying
language even for a documented path. The current retrieval workflow has its own admission step and is
unchanged by this interface. [Retrieval issue #269](https://github.com/GenerativeFinance/model/issues/269)

The same five synthetic questions compare a term-overlap ranking and these graph hints, with a
five-reference cap on each arm. The graph receives explicit start and end IDs. This benchmark measures
evidence selection after those IDs have been supplied, including contested references. It does not
evaluate entity resolution, final prose, real sources or causal accuracy. Use the existing repository
benchmark for the separate production-shaped retrieval modes.

```bash
PYTHONPATH=tests uv run python tests/knowledge/benchmark_economic.py --traversal --comparison --repeat 400
PYTHONPATH=tests uv run python tests/repo/bench_economic.py --padding 0 --repeat 12
```

The traversal benchmark compares one four-link route with up to 480 irrelevant branches from the same
source. It records `reachability_edges` for the reverse structural search and `edges_examined` for
path expansion. Authority is consulted for viable path expansions. Forward adjacency still has to be
filtered at the nodes reached by the query. The memory measurement covers allocations during the call
and excludes the graph and its retained index. The test covers fan-out and leaves dense overlapping
paths bounded by the existing hop, edge and path limits.

### Synthetic measurements

Four hundred warm replays per configuration used Linux x86-64 and CPython 3.12.14 on the shared runner.
The before and after runs consumed the same mock graph digests. The 485-indicator graph contains
484 relationships, including the 480 dead ends. A 32-edge path-expansion budget finds the full
route with target pruning. The baseline stopped before reaching the target.

| Indicators | Baseline / candidate expansions | Baseline / candidate p50 | Baseline / candidate p95 |
| --- | ---: | ---: | ---: |
| 5 | 4 / 4 | 0.104 / 0.076 ms | 0.470 / 3.108 ms |
| 35 | 34 / 4 | 0.793 / 0.076 ms | 1.496 / 0.267 ms |
| 485 | 484 / 4 | 16.541 / 0.104 ms | 65.925 / 3.116 ms |

The 485-node query used 477,093 and 6,651 bytes of peak traced per-call memory on the baseline and
candidate. The candidate performed four reverse reachability reads in each configuration.
The small graph showed a p95 regression during shared-runner load. The size of the gain depends on
how many branches can lead to the target.

On five matched questions, the graph arm found 10 of 10 judged references, including the one
opposing passage. The term-overlap arm found 8 of 10 and missed that passage. The graph returned
all judged references for five questions and term overlap for three. Of nine fixture relationships,
eight were documented and one contested under the supplied synthetic authority. The graph arm took
0.314 ms p50 per five-question batch and term overlap took 0.028 ms. The synthetic shock graph's
SHA-256 is `09cdf10c0a9823a34127ec9a6310581ca280d67b43611c4837372498c6fe8416`.

## Evidence register

- Reference terminology for sector accounts and separate stock and flow measures. [UN System of National Accounts](https://unstats.un.org/unsd/econstats/national-accounts/Sna/)
- Reference for contingent transmission channels and timing, separate from the fictional lag ranges above. [ECB monetary policy transmission](https://www.ecb.europa.eu/mopo/intro/transmission/html/index.en.html)
- Discovery reference for market and macro time series. [BIS Data Portal](https://data.bis.org/help/tools)
- Read-only product code confirms quarterly GDP and inflation transformations and an unemployment factor. The product register lists version-level rows, including two GF-M49 rows with the same version label. Neither source selects a production profile for this graph. [Pinned GeFi nowcast source](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/macro_nowcast.py#L1-L54) · [Pinned evidence register](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/docs/financial/model-evidence-register.json#L4129-L4180)

Run the fixtures with `uv run pytest -q tests/knowledge/test_economy.py` and the timing script with
`PYTHONPATH=tests uv run python tests/knowledge/benchmark_economic.py`. The timing script prints the
fixture digests. On Linux x86-64, Python 3.12.14 and an AMD EPYC 9V74, a synthetic run concurrent with
the full regression suite measured 2,000 account replays at 0.440 ms median, 5.117 ms p95 and
781 replays/s. 2,000 traversals of the four-step graph measured 0.103 ms median, 0.663 ms p95 and
2,702 traces/s. These timings cover already
validated objects and exclude source review, I/O and data admission.

| Fixture | Canonical SHA-256 |
| --- | --- |
| Island | `cb2dd35eb0369ff77f3a1d45382a8603c62c83ff27816166a368247443ccdeab` |
| Mainland | `c1b4c17cfd963dea50f1e4327b6a65defea647cc0aac1b7d0617807b3c60da2d` |
| Policy graph | `98b3310b46dc1664aa646a1ed3ffe59de721371fcf793a164b5fb81898eab140` |

Both contracts are additive. Reverting the introducing commit removes the synthetic API
without migrating the dataset store or changing existing specialist activation.
