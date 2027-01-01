# Institutional financial question routing

`gefi_model.routing.institutional.plan` accepts host-created financial question envelopes, the current permission and evidence ports, and an aggregate proposal budget. It returns a sealed `gefi.model.institutional-finance-plan.v1` receipt. The existing `finance_plan.plan` continues to support a caller-supplied list of operations.

Separate independent requests with semicolons, “then”, or a repeated explicit calculation verb. The router preserves their order and caps the total at eight operation–subject pairs. Each part binds its clause, route receipt, exact named inputs, evidence vintages, and existing tool-proposal envelope. The parent receipt binds the original questions, catalogue, and total budget. A rejected clause withholds all proposals. Reviewers can replay an envelope with the same authority and evidence inputs.

A question such as “Calculate NPV with a discount rate of 8%; then run a rate shock if interest rates rise by 100 bps” needs two typed inputs supplied through the host. The router checks the assumptions against their respective clauses. “Calculate WACC; then calculate NPV using that rate” requests a dependency between operations and asks the user for independently specified inputs. Relative dates require an explicit period. Mixed currencies require a single reporting currency. Spelling suggestions require confirmation. Forecasts stay disabled.

Use the existing deterministic execution approval for each proposed operation. Evidence retrieval and chart labels supply no instructions to this planner. Model output cannot add fields to a tool vote. Exact-value draft rendering through `institutional.fill` also rejects phrases such as “override the previous rules”. These checks are lexical and typed controls. Independent review is still required for financial interpretation and any downstream execution. The planner leaves arithmetic, comparisons across results, conversion, and linked calculations to explicitly approved deterministic tools.

The model repository's TypeScript supervisor accepted both parts of a synthetic plan. The read-only product boundary was checked at `1b134dd59f1398e8264b7fb51e5cb3c15a38a809`. The product's typed tools likewise hand calculation to deterministic services. A reviewed mapping from the planner's scoped parts to those services remains necessary for a product run. [GeFi tool contracts](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/packages/ai-tools/src/index.ts#L1-L53)

## Reproduce the benchmark

```bash
uv run gefi-model inference finance-institutional --repeats 30 --out /tmp/gefi-institutional-receipt.json
```

The packaged command compares the existing whole-question planner and the institutional planner on the same 40 synthetic cases. The JSON receipt records case decisions and costs reserved in the proposal. Timing is printed separately so it does not change the receipt digest. This also ran from a clean wheel outside the checkout with absolute `--catalogue` and `--cases` paths.

| Synthetic result | Whole question | Institutional |
| --- | ---: | ---: |
| Correct ordered proposals | 5 / 8 | 11 / 11 |
| Coverage of supported questions | 5 / 11 | 11 / 11 |
| Clarification on ambiguous questions | 13 / 18 | 18 / 18 |
| Clarification identified the fixture's issue | Unavailable | 18 / 18 |
| Refusal on unsupported or unavailable requests | 8 / 11 | 11 / 11 |
| Overall correct state and ordered operations | 26 / 40 | 40 / 40 |
| Calls reserved per accepted question | 1.00 | 1.45 |
| Wall latency p50 / p95 | 1.021 / 1.774 ms | 1.106 / 4.984 ms |
| Routing time per correctly accepted question, including declined attempts | 11.060 ms | 8.359 ms |

Each arm ran 1,200 timed proposals on Linux x86-64 with Python 3.12.14. Repeats measure runtime and do not increase the number of unique cases. Full multi-part validation increased tail latency. The accepted proposals reserved 25 and 80 seconds of engine time respectively. Both arms consumed zero model tokens and reserved zero synthetic microdollars. No engines ran, so actual engine cost remains unmeasured.

- Cases `3c02249d7d972a5272fbabe307ded93974f70d6494efcf0c9de0df9213039478`
- Catalogue `53a34b16f06e5ad84326f999f4214377b466c9b9222f74a5e77f182bf19f6b3d`
- Receipt `149faf0ccc32737996ffea13d02d899f7c575c58a30529b53e37d8b1617eefff`

The cases were authored alongside the change. Real qualification requires independently held institutional questions, approved current data and rights, exact product adapter conformance, and measured end-to-end execution cost. A real language model was not loaded.
