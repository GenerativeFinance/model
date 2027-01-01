# Inventory evidence at scale

Refs #65, #66, #67, #68, #69 and #122. Execution evidence in this report is `integration: mock`. Product citations describe declarations at `a81d26931d59006789e1157a0260df00c39da205`.

## Coverage and data quality

| Resource family | What the fixtures establish | What still requires evidence |
| --- | --- | --- |
| Accounts, zones and Workers | Native IDs can repeat across accounts. Bindings and reverse paths resolve only in the owning account. A targeted refresh preserves the other account's history and its original observation times. | Live account grants, provider ownership and health require authorized readback. |
| Worker and Pages deployments | Recorded production deployments, traffic shares and linked versions can support time-bounded answers. Expired or revoked inputs suppress serving details, including after recovery from an earlier copy. | Fresh, complete deployment evidence is required before using a serving claim. Repository declarations, preview deploys and upload order give no live serving proof. |
| D1, R2, KV and queues | Scoped fixtures cover Worker bindings, database metadata, buckets, namespaces, producers and consumers. Conflicting records and failed collection reads yield unknown state. A later complete D1 collection can establish deletion in that scope. | R2 listing covers the default jurisdiction. Gated summaries need the approved resource-specific rights. Bodies, values and active delivery health are outside these reads. |
| Compute | Fixtures exercise Durable Objects, Vectorize, Workers AI, AI Gateway, Workflows and Containers metadata. Relationships depend on typed, resolved targets. | Model catalogue entries give no caller, budget or execution proof. Provider entitlements and Container placement need verification. |
| DNS and security policies | Scoped fixtures cover DNS, route, ruleset, Access, Gateway, API Shield and TLS metadata. A reverse traversal separately checks that the caller may see the source and scope of a gap before publishing its details. | Missing settings or inaccessible details leave protection unestablished. Effective enforcement and configuration in a real estate need separate evidence. |

The approved-read synthetic fixture produced 52 resources and 85 relationships. The coverage reporter classified 31 product rows as complete for their modeled enumerations and seven as partial, with 16 products listed as unsupported by discovery. It recorded one missing ledger, three missing links and four unconfirmed permissions. These counts apply to the fixture and its operation register. [Full operation-level capability matrix](inventory-capabilities.md)

The pinned API Worker declares D1, R2, KV and Vectorize bindings, including placeholder D1 and KV IDs. The Pages guide describes production and fork-preview projects. The isolated intelligence estate explicitly declares an unprovisioned state. [API Worker configuration](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L80-L88) · [Pages guide](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/infra/pages/README.md#L5-L25) · [Intelligence estate specification](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/isolation.v1.json#L4-L42)

## Authorization and restore

Each agent-facing walk checks the root before traversal and the resources it enters. An unauthorized node cannot bridge the path. Evidence-gap checks share the 1,001-decision limit with the walk and reuse decisions only within the request. When a gap names an existing resource and a different resource scope, both require permission. Withheld details yield a generic gap. A bounded walk reports that its coverage is partial.

Historical pictures omit revoked bindings and stop impact walks at revoked nodes. Worker and Pages serving claims depend on the visibility of the deployment and its compared versions. They expire at the earliest applicable observation across the parent, deployment reads, versions and linking observations. Presence of the parent is tracked separately. The same checks apply to retained archive readers and evidence rechecks.

For archive recovery, use the expected head and current revocation floor maintained outside SQLite. The test refuses a pre-revocation backup when its head differs from the current expected head. An authorized replay of that backup with its known historical head and the current floor suppresses both revoked deployments and their derived serving claims. Unaffected data stays available. This controls the filtered history interface. Raw snapshot and ownership maintenance require separate operator control, and cached answers outside the archive still need their own invalidation. The tests cover local SQLite recovery with synthetic evidence. [Archive recovery procedure](archive-operations.md)

## Reproduction and performance

Run from `connectors/cloudflare` on Node 22.24.0:

```bash
node --test tests/C/{evidence-boundary,graph,history,infrastructure,posture,workers,archive,impact,compaction}.test.ts
node --expose-gc tests/C/bench-relationships.ts 10000
node --expose-gc tests/C/bench-relationships.ts 100000
node --expose-gc tests/C/bench-archive.ts 10000 50000
node --input-type=module -e 'import { coverageReport } from "./inventory/report.ts"; import { fullApprovals, scan, scopeA } from "./tests/C/cloud.ts"; const {snapshot}=await scan({scope:scopeA({approvals:fullApprovals})}); console.log(JSON.stringify(coverageReport(snapshot),null,2));'
```

All six boundary tests pass on the candidate. Five fail on base `c4a217ed5103f66dc2de88c4fdc9a09e3f38c788`. The two-account conflict, outage and deletion sequence passes on both revisions.

The relationship measurements are medians of three alternating fresh processes per revision on a shared Linux runner. Both versions use 1,001 decisions and return 1,000 visits on the bounded walk. Full walks and peak RSS include fixture index effects and vary by process.

| Relationships | Warm bounded traversal, base → candidate | Full reverse walk, base → candidate | Peak process RSS, base → candidate |
| ---: | ---: | ---: | ---: |
| 10,000 | 5.11 → 7.00 ms | 15.42 → 14.88 ms | 181 → 180 MiB |
| 100,000 | 7.42 → 9.61 ms | 182.35 → 243.35 ms | 823 → 837 MiB |

Warm bounded traversal CPU medians at 100,000 relationships were 11.25 ms and 11.55 ms. This pass establishes a bounded authorization cost for coverage evidence. The large raw reverse walk measurements varied and show a slower candidate run.

The archive workload writes four versions of a five-account estate, refreshes one account per step, checks its inventory counts against the synthetic ledger, reopens SQLite with the known head, and measures 100 Worker evidence records. Archive RSS is the process reading at the end of the run. The same fixture and workload are used on both revisions.

| Archive resources | Relationships | Reopen four versions, base → candidate | Evidence p50, base → candidate | Evidence p95, base → candidate | End process RSS, base → candidate |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 9,976 | 15,653 | 7.19 → 7.11 s | 1.53 → 0.24 ms | 20.02 → 2.15 ms | 568 → 549 MiB |
| 49,816 | 78,213 | 48.05 → 36.16 s | 8.01 → 0.26 ms | 53.42 → 0.70 ms | 2,090 → 2,412 MiB |

The 9,976-resource row is the median of three alternating runs. The 49,816-resource row is one run per revision with other repository checks running on the shared host. Treat the large run as a capacity observation. Both revisions matched the expected inventory counts at both sizes. Four recorded versions used 2.3 MiB and 11.3 MiB of SQLite storage respectively.
