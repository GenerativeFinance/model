# Infrastructure intelligence (Session C)

Read-only inventory of the Cloudflare resources assigned to one project. Refs #65, #66, #67, #68, #69; parent #50.

`integration: mock`. Every result here comes from invented data. No Cloudflare account, token or live service was used.

| Note | Holds |
| --- | --- |
| [handoff.md](handoff.md) | Status of each criterion, interfaces for the other sessions, what was not run |
| [transcripts.md](transcripts.md) | One success and one denied control for each issue |
| [gefi-reconciliation.md](gefi-reconciliation.md) | What the product repository declares, and where it disagrees with itself |
| [evaluation.md](evaluation.md) | 10,000 resources: completeness, latency, memory, leakage |

## How it fits together

```text
granted scope ─> Scan ─> adapters (workers, storage, compute, edge) ─> snapshot (observed) ─┐
                 policy and approvals are asked before every request                        ├─> list, search, inspect, traverse
repository files ─> readers ─> snapshot (intended) ─> reconcile rules                       ┘   drift, impact, compareIntent
```

- **Snapshot**: nodes, edges, coverage cells, gaps and unresolved references, sealed by a digest. `plane` is `observed` or
  `intended`. The two are never merged; `compareIntent` shows them side by side.
- **Ref**: `ref_` and 40 hex digits, derived from project, environment, account, zone, kind and provider id. It reveals none
  of them and grants nothing.
- **Coverage cell**: one enumeration and its state. Absence means something only if the cell is `complete` under the same filter.
- **Gap**: a typed reason why something is unknown, for example `denied`, `not_entitled`, `approval_required`, `link_missing`.

## Use

```ts
const { snapshot } = await runScan({ scope, provider, policy, clock, integration: "mock" },
  [workersAdapter(), storageAdapter(), computeAdapter(), edgeAdapter({ contentKey })]); // edge goes last
const graph = new ResourceGraph(snapshot);
workersDependingOn(graph, databaseRef);      // which Workers use this database
routesReaching(graph, deploymentRef);        // which routes reach this deployment
queuesMissingConsumers(graph);
dependentsOf(graph, bindingRef);
configurationsForMigration(intendedGraph, ref);
affectedBy(graph, { ref, action: "delete" });
missingEvidence(graph);
compareSnapshots(yesterday, today);
```

`inventoryHandlers` gives `cf_list`, `cf_search` and `cf_inspect` for Session A's connector.

Each impact answer is `complete` or `partial`. `partial` means that the items are true but others may exist, and
`missingEvidence` says why.

## What it will not do

| Not done | Instead |
| --- | --- |
| List a shared account | Reads allow-listed ids one by one. A kind with no such read is `blocked` |
| Return key names, object names, SQL, DNS content, policy members, variable values, source or image tags | Counts, closed classes and digests |
| Read schema, keys, objects or source without an approval | `approval_required` |
| Call an endpoint whose permission is unconfirmed (registrar, containers, single R2 bucket) | `permission_unconfirmed` until the host confirms it |
| Say that a Worker calls a given model or gateway | Which model is decided in code, so the answer stays `partial` |
| Claim that a wildcard or path protects a host | No edge |

## Failures

| Seen | Meaning | Do |
| --- | --- | --- |
| Cell `denied` or `failed` | The read did not finish. Older resources become `unknown`, never `removed` | Repeat the scan. If it stays, ask the owner of the credential |
| `count_mismatch`, `cursor_loop`, `page_limit` | Paging was not trustworthy | Repeat. Raise `maxPages` only if the estate has really grown |
| `ownership_mismatch` | A zone belongs to another account, or an object lies outside its prefix | Stop and check the grant |
| `conflict` | One id arrived twice with different content | Repeat. If it stays, report the provider's answer |
| `snapshot_stale` | The oldest read is older than the limit | Scan again. Do not raise the limit |
| `InventoryError("denied")` | Revoked scope or foreign handle. Both look the same on purpose | Check the assignment |

**Escalate** to the policy owner (Session B) for refusals and grants, and to the connector owner (Session A) for transport
faults. A suspected leak goes to the security owner first; keep the snapshot out of issues and logs.

**Roll back** by removing the handlers from `ports.handlers`. Nothing was changed at the provider, so there is nothing to
undo there. Delete the snapshot files that the host stored.
