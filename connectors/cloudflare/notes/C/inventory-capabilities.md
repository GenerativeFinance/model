# Inventory capability and dependency coverage

Refs #65, #66, #67, #68, #69, #122. Evidence for adapter behavior is `integration: mock`. Product citations describe repository declarations at the pinned revision.

| Resource | Supported in scoped fixtures | Partial, gated or unsupported coverage |
| --- | --- | --- |
| Accounts and zones | Resolves explicitly granted accounts and verifies zone ownership before deeper reads. | Discovery omits global enumeration. Shared accounts require allow-listed IDs and a targeted read for that resource kind. |
| Workers, routes and bindings | Worker metadata, builds, versions, deployment traffic splits, custom domains, route targets and binding target identities. | Source digest comparison needs separate source approval. Deployment detail and the `workers.dev` subdomain read are outside registered inventory. Binding names do not prove secret values, and some binding families such as Hyperdrive have no modeled target. |
| Pages | Project and domain metadata, production and preview deployment records, links to backing DNS records and known serving deployments. | Build settings and deployment identity describe the returned records. The adapter cannot establish live application health or runtime binding use. Deployment detail is outside inventory. |
| D1 | Database metadata, jurisdiction where provided, Worker-to-database relationships. | Schema summaries require a database-specific approval for a fixed read-only statement. Migration status needs a reviewed baseline. Arbitrary SQL and row access are unsupported. |
| R2 | Bucket metadata and binding targets. | Listing covers the default jurisdiction. Single-bucket detail is permission-gated. Prefix-scoped object summaries require approval and a bucket-bound read-only S3 principal. Object bodies and the proposed managed-domain, custom-domain and CORS reads are outside current inventory. |
| KV | Namespace metadata and binding targets. | Key summaries require namespace-specific approval. Values are outside inventory. |
| Queues | Producer bindings, known Worker consumers, consumer configuration and dead-letter links. | Missing consumer details leave a gap. Message payloads and active delivery health are outside inventory. |
| Durable Objects | Namespace, class, backing Worker, and binding links when targets resolve. | Object instances, state and storage contents are outside inventory. |
| Vectorize | Index configuration and resolved Worker index bindings. | Vector records, query results and model execution are outside inventory. |
| Workers AI | Model catalogue entries and Worker AI binding presence. | The catalogue gives no deployed-model, caller, entitlement or budget evidence. A caller-to-model lookup remains partial when metadata cannot identify the model. |
| AI Gateway | Gateway authentication, log settings, cache and rate-limit metadata. | Caller links, prompt and response content, and usage evidence are outside inventory. |
| Workflows and Containers | Workflow definition, implementing Worker and instance counts when present. Container metadata can link its Durable Object namespace and reported placement. | Container reads require explicit permission confirmation. Runtime traces and instance health are outside inventory. |
| DNS and registrar | DNS record types and names, keyed content digests, and supported hostname or target links. | Raw record values and registrar contact data are omitted. Registrar inventory requires permission confirmation. DNS evidence does not establish traffic delivery or ownership outside the granted zone. |
| WAF, Access, Gateway, API Shield and TLS | Scoped ruleset, application, policy, zone setting and API Shield metadata. Links reflect observed protection and execution references. | Principal values and raw expressions are omitted. An incomplete detail read, missing execution target or missing zone setting cannot establish effective protection. |

Every row needs current account and zone scope plus authorization for the individual operation. A denied or revoked request yields no resource information. `approval_required` and `permission_unconfirmed` mean the connector withheld a gated read. `unsupported` and `not_entitled` capture distinct provider outcomes. A timeout, partial enumeration or unresolved dependency is insufficient evidence to mark a resource or link absent. [Operation register](../../inventory/operations.ts) · [Coverage and response handling](../../inventory/scan.ts)

## Product comparison

- The pinned API Worker declares its production route, D1, R2, KV and Vectorize bindings. D1 and KV IDs are placeholders. The inventory can resolve these binding types once authorized readback supplies the corresponding resources. [GeFi API Wrangler configuration, lines 80–86](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L80-L86)
- The Pages guide names the primary project and its domains plus a separate fork preview project. Scoped Pages and DNS reads can check these identities and deployments. The guide provides configuration intent. [GeFi Pages guide, lines 5–25](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/infra/pages/README.md#L5-L25)
- The intelligence isolation specification declares D1, R2 and a queue and explicitly marks the estate unprovisioned. The inventory supports those resource types, including observed Worker producers and consumers when their links resolve. [GeFi isolation specification, lines 4–42](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/isolation.v1.json#L4-L42)

## Regression evidence

The graph fixtures check reverse paths from store and compute resources to their exact Worker, Worker routes, Pages DNS and Access policies. A separate refresh fixture uses the same Worker ID, D1 ID, D1 label and binding name in two accounts. When D1 enumeration times out in the refreshed account, the unrefreshed account stays intact and the local D1 state is unknown. A scoped caller receives no foreign dependency. The incremental and full snapshots have the same normalized content digest.

During traversal, policy is consulted only for candidates within the depth and decision bounds. A denied node stops traversal of its branch. The start plus at most 1,000 candidate decisions are checked. The result reports `page_limit` when the traversal stops at a bound and `target_hidden` for a candidate that was actually withheld. Each new traversal consults current policy.

The archive suite exercises interrupted staging, reopening verified candidates, revocation of cached handles and reopening old backups with a current independent revocation floor. Operators must retain and supply the authority floor and expected archive head, close old reader handles, and control backups and raw maintenance interfaces. [Archive operations](archive-operations.md)

## Reproduce the synthetic measurements

Use Node 22.24.0 from the connector directory. Run each relationship size in a fresh process. To compare with main at `6fc9710dc557b5ae8c30318540346d289051a0be`, run the same benchmark script against the inventory modules at each revision.

```bash
node --test tests/C/graph.test.ts tests/C/archive.test.ts tests/C/compaction.test.ts
node --expose-gc tests/C/bench-relationships.ts 10000
node --expose-gc tests/C/bench-relationships.ts 100000
node tests/C/bench-compaction.ts 10000 50000
```

The relationship workload checks a complete forward walk and reverse walk over exactly the requested number of edges. It reports the first bounded query and the median of six subsequent queries. It also checks two 50-row scoped pages, unknown drift after an incomplete read, and identical denials for foreign and unknown references. Peak RSS includes building the fixtures, their graph and the drift comparison.

Three interleaved runs per revision and size on a shared runner produced the following medians. Warm timings are medians of the per-process medians.

| Relationships | First bounded query, main → branch | Warm bounded query, main → branch | Warm query CPU, main → branch | Peak RSS, main → branch |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 147.13 → 37.19 ms | 46.41 → 15.88 ms | 33.26 → 13.12 ms | 181 → 178 MiB |
| 100,000 | 814.00 → 11.72 ms | 427.76 → 7.23 ms | 290.76 → 8.14 ms | 896 → 890 MiB |

Both revisions authorized the same root and 1,000 candidates and returned the same number of visits. Main reported `target_hidden` even with every candidate authorized. The branch reported only `page_limit`. Scoped list and search retained the exact 52 decisions per 50-row page. At 100,000 relationships, the branch took 1,130 ms for a full forward walk, 406 ms for the multi-root reverse walk, 985 ms for the first search and 3,892 ms to compare drift.

The unrestricted reverse walk took 253 ms on main in the process benchmark. In two same-process controls that alternated revisions on one snapshot with garbage collection before each walk, warm median CPU times were 191 → 220 ms and 339 → 329 ms. Shared-runner timings varied and the improvement is demonstrated for bounded queries.

The archive workload records four versions with changes in one account. It checks surviving answers after a scoped compaction, then reopens the staged candidate using its verified head and the authority floor. The requested sizes produce 9,976 and 49,816 resources.

| Archive resources | Staged candidate | Peak disk | Plan | Stage | Verification within stage | Reopen | Surviving answers checked |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 9,976 | 2.3 → 2.0 MiB | 4.3 MiB | 1.11 s | 96.73 s | 72.25 s | 9.57 s | 40,425 |
| 49,816 | 11.3 → 10.0 MiB | 21.3 MiB | 3.85 s | 343.52 s | 226.06 s | 47.51 s | 202,025 |

The candidate files omitted 1,891 and 9,411 resources, respectively. End-of-run process RSS was 750 and 2,542 MiB. Verification accounted for most of staging time on this shared runner. The benchmarks exercised the existing PR #243 compaction implementation.
