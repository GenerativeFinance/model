# GeFi estate and specialists

Read from [`GenerativeFinance/gefi`](https://github.com/GenerativeFinance/gefi/tree/63aeb9c7c36551db32cf36df91465506857b4271) at `63aeb9c7c36551db32cf36df91465506857b4271`, the newest commit of its `main` on 2026-12-25.
Git blobs only; nothing there was run or changed. **This describes files, not running systems.**

```bash
GEFI_REPO=<clone> node --test tests/C/estate.test.ts tests/C/specialists.test.ts
```

[gefi-estate-table.md](gefi-estate-table.md) lists 33 parts and 29 links with their lines. A quote that a later commit no longer
contains is reported as `unsupported` and its part is not drawn.

## What the files say

- The Pages site has no declared path to a calculation service. The API, the quant engine and PostgreSQL appear only in a compose file.
- No Worker that Cloudflare would deploy uses PostgreSQL.
- The isolated calculation runner, the output store and the job log are code that the running platform does not call. Their own
  documents say so.
- The queue Worker and the object side of the outputs are trials.
- Collector, indexer and reader of the model intelligence system are specified and unprovisioned.
- The Cloudflare graph is the same as at the earlier commit `a81d269`: 215 nodes, 401 edges, 63 findings.

## Specialists (#35 to #38)

| Record | State |
| --- | --- |
| Profiles | 92 |
| Declared versions | 120. Every declaration has the digest that the register states. 21 profiles have no declared version |
| Engines | 114 versions match a pinned digest. 6 have no pinned digest: `credit-oracle`, `liquidation`, `monte-carlo-run`, `mortgage-hazard`, `real-options`, `underwriting-pricing` |
| Dataset need | 0 versions name a dataset. 106 say nothing, 13 need none, 1 needs a snapshot without a name (`carry-trade-1.1.0`) |
| Evidence | 46 profiles have admitted evidence that passed. 31 have none, 14 have studies only, 1 failed |
| Owner | 0 profiles have one |
| Duplicate version | `working-capital-1.0.0` names two declarations with different entry points |

So `readiness` is `blocked` for all 92, at least by the missing owner. That is the state of the records, not a judgement of the models.

The 168 proposals and 140 extensions of #35 exist only in private research. They were not read, and no identifier was
invented for them. #35 to #38 are not finished by this work.

## Decisions for the product and knowledge owners

1. Assign an owner to each specialist, and name the datasets that each version needs.
2. Pin the six engine digests, and give the two `working-capital` declarations separate versions.
3. The knowledge store refuses a revision that is not the current one. A historical question about an older dataset revision
   therefore cannot be admitted there today.
4. All sources in the product's public register currently permit nothing. No dataset can pass until a rights officer decides.
