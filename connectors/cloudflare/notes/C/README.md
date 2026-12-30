# Infrastructure intelligence (Session C)

Read-only inventory of the Cloudflare resources assigned to one project. Refs #65, #66, #67, #68, #69; parent #50.

`integration: mock`. Every result here comes from invented data. No Cloudflare account, token or live service was used.

| Note | Holds |
| --- | --- |
| [inventory-capabilities.md](inventory-capabilities.md) | Supported and restricted reads, scoped graph regressions, benchmark results |
| [handoff.md](handoff.md) | Status of each criterion, interfaces for the other sessions, what was not run |
| [provenance.md](provenance.md) | Worker source, identities, history, data provenance, specialists |
| [transcripts.md](transcripts.md), [transcripts-provenance.md](transcripts-provenance.md) | One success and one denied control for each issue |
| [gefi-reconciliation.md](gefi-reconciliation.md) | What the product repository declares, and where it disagrees with itself |
| [gefi-estate.md](gefi-estate.md), [gefi-estate-table.md](gefi-estate-table.md) | Services, stores, catalogue, evidence, queues and specialists of the product |
| [repository-graph.md](repository-graph.md) | The product as a graph: figures, digests, findings and how to make it again |
| [evaluation.md](evaluation.md) | 10,000 and 50,000 resources: completeness, latency, memory, leakage |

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
- **Drift**: `added` and `removed` are proven by a complete read of the other snapshot. Otherwise a resource is `discovered` or
  `unknown`. A renamed environment is `scope_changed`.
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

Digests of DNS content and of Access, Gateway and WAF rules are keyed with `contentKey`, so a guessed address cannot be
confirmed. Keep the key secret and stable: with a new key, every digest changes and shows as drift.

Approvals name a bucket or Worker. When the scope has several accounts they must say `account alias/name`.

A Pages project lists its custom hostnames even if their zone was not granted, because the names belong to the assigned
project. A Workers domain in such a zone is left out.

## What it will not do

| Not done | Instead |
| --- | --- |
| List a shared account | Reads allow-listed ids one by one. A kind with no such read is `blocked` |
| Return key names, object names, SQL, DNS content, policy members, variable values, source or image tags | Counts, closed classes and digests |
| Read schema, keys, objects or source without an approval | `approval_required` |
| Say that an unlisted bucket does not exist | `default_jurisdiction_only` |
| Permit a use of data | `needs_admission` at most |
| Call an endpoint whose permission is unconfirmed (registrar, containers, single R2 bucket) | `permission_unconfirmed` until the host confirms it |
| Say that a Worker calls a given model or gateway | Which model is decided in code, so the answer stays `partial` |
| Claim that a wildcard or path protects a host | No edge |

## Failures

| Seen | Meaning | Do |
| --- | --- | --- |
| Cell `denied` or `failed` | The read did not finish. Older resources become `unknown`, never `removed` | Repeat the scan. If it stays, ask the owner of the credential |
| `count_mismatch`, `cursor_loop`, `page_limit` | Paging was not trustworthy | Repeat. Raise `maxPages` only if the estate has really grown |
| `ownership_mismatch` | A zone belongs to another account, or an object lies outside its prefix | Stop and check the grant |
| `malformed` | A record was unusable or a field had the wrong type. Its values are not compared | Report the provider's answer. The API may have changed |
| `conflict` | One id arrived twice with different content | Repeat. If it stays, report the provider's answer |
| `snapshot_stale` | The oldest read is older than the limit | Scan again. Do not raise the limit |
| `InventoryError("denied")` | Revoked scope or foreign handle. Both look the same on purpose | Check the assignment |

**Escalate** to the policy owner (Session B) for refusals and grants, and to the connector owner (Session A) for transport
faults. A suspected leak goes to the security owner first; keep the snapshot out of issues and logs.

**Roll back** by removing the handlers from `ports.handlers`. Nothing was changed at the provider, so there is nothing to
undo there. Delete the snapshot files that the host stored.
