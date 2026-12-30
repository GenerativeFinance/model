# Cloudflare inventory follow-up

Model baseline `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`. The merged inventory already handles provider pagination, stable references, source provenance, account-level incremental scans, coverage-aware drift, and staged archive compaction. This follow-up hardens those paths. All runtime results use synthetic fixtures.

## Inventory and authority

- List and search seek to the cursor, check current authorization as they walk the ordered candidates, and stop at the next visible row after the page. Search caches one ordering per inventory instance. It rechecks policy on every page, including when a cursor was issued before a revocation. List and search also authorize coverage details before returning them.
- Incremental scans reject a damaged or out-of-scope base and stale scan clock before provider I/O. Replacement accepts records only from the part's declared accounts and their granted zones and environments. A complete synthetic increment still matches a clean scan by content digest. An unsuccessful read yields unknown drift.
- Worker traffic splits require distinct versions and finite shares between zero and 100 that total 100 within 0.01 percentage points. Malformed deployments keep a gap and provide no version activation edges. Historical serving also checks that the versions belong to the Worker. A tie for the newest version leaves it unknown.
- Archive reads stop when the archive closes or becomes unusable, including reads through previously captured methods. Reopening an older backup applies the current floor before serving. A restore cannot lift a floor that is still in force, and compaction requires matching effective revocations and timestamps. Unknown snapshot manifest formats are refused.

## GeFi declarations and connector coverage

The read-only Git comparison used the documented pin `a81d26931d59006789e1157a0260df00c39da205` and GeFi main at `89a59d421516c2273dd5a2a36b99da107dbe134a`. The same 23 declarations produced 215 nodes at each commit. Edges changed from 401 to 395, all six from `configured_by`. The static reconciliation added six `no_deployment_path` findings as the declared deploy workflow changed. These findings are limited to the supported declarations and workflow parser. [Deploy workflow](https://github.com/GenerativeFinance/gefi/blob/89a59d421516c2273dd5a2a36b99da107dbe134a/.github/workflows/deploy-cloudflare.yml#L236)

| GeFi file evidence | Connector coverage and limits |
| --- | --- |
| Worker routes, service bindings, D1, R2, KV and Vectorize declarations. [API Wrangler config](https://github.com/GenerativeFinance/gefi/blob/89a59d421516c2273dd5a2a36b99da107dbe134a/infrastructure/cloudflare/workers/api/wrangler.jsonc#L26) | Observed adapters can link routes, service targets and approved storage or Vectorize resources. Actual deployments, builds, traffic splits and database jurisdiction need observed evidence. |
| The Pages project and custom domains. [Pages README](https://github.com/GenerativeFinance/gefi/blob/89a59d421516c2273dd5a2a36b99da107dbe134a/platform/infra/pages/README.md#L7) | Scoped Pages and DNS reads can check what resolves and what Pages serves. A declaration gives no TLS, WAF, Access, Gateway or API Shield state. |
| The intelligence estate names Workers, D1, R2 and a queue and marks the estate unprovisioned. [Isolation specification](https://github.com/GenerativeFinance/gefi/blob/89a59d421516c2273dd5a2a36b99da107dbe134a/infrastructure/cloudflare/intelligence/isolation.v1.json#L4) | The graph supports producers, consumers and dead-letter destinations when read. Durable Object inventory exposes namespace and class metadata. Approval-gated D1 schema, KV key summaries, and bucket-scoped R2 object summaries require separate grants. R2 enumeration covers the default jurisdiction. |
| The declaration graph has no separate Workflow, AI Gateway instance or Container node at this commit. | The observed adapter supports Workflow and AI Gateway metadata. Container permission is unconfirmed in the connector registry and the read is blocked unless the host explicitly confirms it. Account-specific entitlements remain unknown. |

## Synthetic benchmarks

Run in `connectors/cloudflare` on Node 22.24.0, once for each size in a fresh process. The fixture has exactly the requested number of Worker-to-binding edges. The runner asserts a complete walk, ordered 50-row results across two pages, indistinguishable foreign and unknown handles, and unknown drift when a binding disappears during a partial read.

```bash
node --expose-gc tests/C/bench-relationships.ts 10000
node --expose-gc tests/C/bench-relationships.ts 100000
node tests/C/bench-compaction.ts 10000
node tests/C/bench-compaction.ts 50000
```

| Relationships | Warm list, main → branch | Warm search, main → branch | Policy decisions per page, main → branch | Peak RSS, main → branch |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 19.87 ms → 0.19 ms | 23.56 ms → 0.30 ms | 10,000 → 52 | 211 → 196 MiB |
| 100,000 | 86.14 ms → 2.63 ms | 433.50 ms → 0.34 ms | 100,000 → 52 | 901 → 907 MiB |

Warm figures are the mean of five queries per process. RSS is the process high-water mark including fixture construction, graph traversal and drift comparison. The first 100,000-relationship run measured cold search at 883 ms on main and 2,659 ms on the branch. Graph construction, which includes the same validation on both versions, ranged from 2.4 to 4.5 seconds in that pair on a shared runner. In the repeat at that size, cold search was 1,634 ms on main and 1,595 ms on the branch. Both runs confirmed the policy decision counts. First search still builds the search entries and orders the matches. Pages with many denied candidates can scan beyond the page size.

The archive benchmark records four versions with changes in one account. The planner retains content identical in other accounts, rewrites parts that mention revoked data, and removes the revoked account's part. Times include SQLite and all surviving-answer verification on this shared runner.

| Resources | Before → retained | Peak disk | Plan | Stage | Verification within stage | Reopen candidate |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 9,976 | 2.3 → 2.0 MiB | 4.3 MiB | 0.81 s | 46.18 s | 30.49 s | 3.59 s |
| 49,816 | 11.3 → 10.0 MiB | 21.3 MiB | 2.04 s | 266.73 s | 168.52 s | 30.74 s |

The candidates omitted 1,891 and 9,411 resources and passed 40,425 and 202,025 surviving-answer comparisons, respectively. End-of-run RSS was 707 and 2,499 MiB. This compaction is scoped to revocation. Age-based expiry affects evidence freshness and does not remove historical versions.

[Archive operations](archive-operations.md) describes the host restore procedure. The latest authority and the expected archive head belong in independent host storage. Retire old reader handles before restoring or replacing an archive. Use the filtered history query methods for operator-facing results. The raw snapshot iterator, revocation list and part census are maintenance interfaces and can contain withheld data. Backup custody, responses already delivered, and physical media erasure stay with the operator.
