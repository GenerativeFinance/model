# Connector capability audit

Model baseline `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`. GeFi reference pin
`a81d26931d59006789e1157a0260df00c39da205`. Refs #58, #59, #60, #61, #118 and #161.

The provider review used the public Cloudflare OpenAPI source at `2b56d7f1e030755712fd39237599dfefe977ca7d` and the
public documentation source at `e2d5f6ce237f3e89c06d3bf93b4a8620d82577f0`. The repository's reviewed OpenAPI pin is
`194ec6f335455631b89ae8d33a1ceb991831076b`. [OpenAPI source](https://github.com/cloudflare/api-schemas/tree/2b56d7f1e030755712fd39237599dfefe977ca7d) ·
[Rate-limit documentation](https://developers.cloudflare.com/fundamentals/api/reference/limits/)

## Catalogue

| Classification | Coverage | Evidence |
| --- | --- | --- |
| Public schema comparison | 85 reviewed REST rows across 84 method/path pairs. The D1 query route has distinct read and write policies. | The pinned diff found one permission addition and zero blocking changes. The four unregistered proposals had zero changes. |
| Simulated connector | 91 registry entries across REST (86), GraphQL (3), R2 S3 (1) and local Wrangler evidence (1). The registry marks 48 supported and 37 gated. Of the 48, 43 meet read-only canary eligibility before the host's additional checks. | Per-operation permissions, protocol, state and exclusions are in the generated compatibility table. All execution evidence in this audit is offline and `mock`. |
| Unavailable | Six registry entries and the unregistered routes and features listed below. | An unavailable entry has a reason and is refused before provider dispatch. |
| Verified against a provider account | Zero operations. | No account, token entitlement, dataset availability, regional coverage or provider response was tested. |

The [compatibility table](reference/compatibility.md) lists all entries individually and identifies the simulation and
approval gates. The architecture decision describes SDK, mapped REST, MCP, IaC, and Python boundaries. [Architecture decision](decision.md)

| Gap | Current decision |
| --- | --- |
| `containers.applications.list` | Upstream now advertises `Workers Containers Read` and `Workers Containers Write`. Keep the row unavailable until an owner reviews the read role, entitlement, resource binding and page-token behavior. The write role has no role in this read path. |
| `accounts.list`, `registrar.registrations.list`, `r2.buckets.get`, `r2.buckets.edit` | These stay unavailable under the reviewed permission mapping. |
| `billing.usage.get` | Restricted alpha. Availability, version and entitlement need confirmation. |
| Worker preview, R2 bucket domains and R2 CORS | Four schema-pinned proposals exist off the dispatch table. The preview endpoint is marked legacy. The R2 reads still need a scoped permission review. |
| Worker versions by `worker_id`, queue consumer update/delete and custom-domain deletion | Present in the upstream API surface. Candidate adapters and explicit approvals are required. The reviewed Worker paths still use `script_name`. |
| D1 SQL, telemetry, R2 objects and GraphQL datasets | D1 uses reviewed read templates; arbitrary SQL stays unavailable. Telemetry and sensitive datasets have separate gates. R2 object metadata uses a bucket-bound S3 principal outside the canary. Bucket listing covers the default jurisdiction only. |

The public limit table lists 1,200 requests per five minutes per user or account token, a separate per-IP limit, and
GraphQL limits that depend on query cost. The connector uses process-local defaults per binding and audience, including a
300-request GraphQL ceiling. It now applies every named provider rate window together and honors a `503 Retry-After`
across calls on the binding. Account-, IP- and fleet-wide coordination outside this process remains with the host.
The canary's durable ledger enforces its separate authorization cap across processes sharing one file. [Official rate-limit table](https://github.com/cloudflare/cloudflare-docs/blob/e2d5f6ce237f3e89c06d3bf93b4a8620d82577f0/src/content/partials/fundamentals/api-rate-limits.mdx)

## Operational behavior and evidence

- Provider dispatch checks the remaining call budget immediately before each send, after asynchronous policy and credential
  checks. Identical outstanding reads share one send and retry sequence only within one invocation and target, and each
  reader gets its own result. Later reads use fresh provider data. Mutations use their separate approved-step path.
- Paged reads project up to 1,000 records in at most ten provider pages per call. Continuations bind the provider page size
  and request parameters. Re-reading a partially returned page whose records changed requires a fresh listing. Existing
  outstanding listing cursors should be discarded when changing connector versions. Record and body limits report an
  explicit gap or refusal. The body limit includes a cap on fragments, even when some fragments are empty.
- Expiry observed on an attempted send is recorded in the ledger. An already-cancelled call reserves nothing. A reservation
  made before expiry or cancellation still counts if transport never starts. An ambiguous exchange is never refunded.
  The preflight remains a read-only observation. A previous backup can carry a smaller counter, so operators must obtain a
  new authorization if the only available ledger is a backup. [Canary checklist](canary-checklist.md)
- The new startup test holds an exclusive SQLite lock until the worker reports that it retried opening the ledger. The
  original intermittent run lacked diagnostics, so its root cause is unresolved. The original exact 500 and every-answer
  assertions remain in the contention test.

Run the drift audit against a local clone of the public Cloudflare schema and record its full revision.

```sh
npm run registry:drift -- /path/to/cloudflare-api-schemas
npm run check
node --test tests/A/canary.test.ts tests/A/canary-faults.test.ts
node tests/A/bench/limits.ts
```

The benchmark measures 64 identical outstanding reads, 1,200 admissions within one rate window, and 500 reservations
followed by settlement on a local SQLite file. `npm run bench` separately measures schema validation, mapping,
mock SDK versus REST build cost, cold start, pagination and large inventories. These commands use no provider network.
Actual authorizations, live entitlements, SDK/MCP behavior outside the fixtures, and independent acceptance remain open.
