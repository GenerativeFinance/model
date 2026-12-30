# Cloudflare read-only canary readiness

**Offline rehearsal passed. Live authorization and qualification are pending.** The provider evidence in this report
has `integration: mock`. No Cloudflare account, credential, dataset entitlement, or live response was exercised.

## Catalogue and official references

Model base `d3e4c5b56824e9aa5b272ef3b1370043af6c3d68` and registry
`1526a9317151614b1de1d889ad77473a1c61b4e4ced6fde240a5438027bf2636`.
The generated contracts cover 18 tools. The registry has 91 entries across REST (86), GraphQL (3), R2 S3 (1)
and local Wrangler evidence (1). Of these, 48 are supported and 43 are eligible for a canary before host-side
scope and approval checks. Another 37 are gated and six are unavailable. The [compatibility table](reference/compatibility.md)
names the chosen permission, protocol and gate per operation.

- The 85 reviewed REST rows match OpenAPI `194ec6f335455631b89ae8d33a1ceb991831076b` with zero drift. The audit
  compares routes, query and path arguments, permission alternatives, body digests, response envelopes and pagination.
  [Pinned OpenAPI source](https://github.com/cloudflare/api-schemas/tree/194ec6f335455631b89ae8d33a1ceb991831076b)
- Current public OpenAPI at `e4aa4bb26d48b0433245e61b439c281206375992` added `Workers Containers Read` and
  `Workers Containers Write` for `containers.applications.list`. The diff reported zero blocking changes and zero
  changes to the four unregistered proposals. The Containers row remains unavailable pending review of the read role,
  entitlement, resource binding and page-token behavior. [Compared OpenAPI source](https://github.com/cloudflare/api-schemas/tree/e4aa4bb26d48b0433245e61b439c281206375992)
- The six GETs in the [owner checklist](canary-checklist.md) use the chosen read permissions from the pin. The token
  verification route is self-verification with no published token-group alternatives. Where the other routes accept
  broad or writable alternatives, the connector continues to require the selected read scope.
- Official documentation at `cf7852efc18cf95779341d1fc5087777f92bedae` lists the 1,200 requests per five minutes
  user/account-token limit, a separate per-IP limit and named rate headers. The GraphQL-specific page gives a default
  quota of 300 queries in five minutes and a one-account scope per query. Dataset limits depend on plan and entitlement.
  The connector uses the conservative 300 default for its process-local GraphQL pacing. The persistent canary cap is
  separate and is shared by processes on one host. [REST limits](https://github.com/cloudflare/cloudflare-docs/blob/cf7852efc18cf95779341d1fc5087777f92bedae/src/content/docs/fundamentals/api/reference/limits.mdx) ·
  [GraphQL limits](https://github.com/cloudflare/cloudflare-docs/blob/cf7852efc18cf95779341d1fc5087777f92bedae/src/content/docs/analytics/graphql-api/limits.mdx)
- The GeFi product reference is read-only at `a81d26931d59006789e1157a0260df00c39da205`. Its deployment descriptor
  supplies context for the existing integration profile. Its compatibility date is distinct from the connector's pinned
  provider API version. [GeFi Wrangler descriptor](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/wrangler.jsonc#L6)

## Offline controls exercised

| Control | Observed result |
| --- | --- |
| #161 startup lock | The worker from `4c9f476`, exercised against the mainline ledger, exited 1 with empty stdout after roughly 2.4 s while an exclusive SQLite lock was held. The mainline worker recovered after reporting a startup retry. The original intermittent failure lacks a trace that can establish its root cause. |
| #161 process contention | Three contention runs passed all 26 tests each, including exactly 500 reservations, each answered, across two competing processes per run. Each run synced 3,223 to 3,325 blocks to another file on the same filesystem and finished in 73.75 to 75.98 seconds during concurrent local verification. |
| #118 shared cap | With a budget of three, competing clients, retry attempts and a restarted client share a single sequence. A paginated read after one prior request consumes the final two reservations and reports incomplete coverage. The restarted client selects no credentials and sends zero requests. |
| Unresolved sends and stop state | Process death, interruption and timeout preserve their reservations. A reservation that finishes after the send deadline is recorded as failed with no transport call. An audit failure blocks local preflight and leaves the unresolved reservation charged. |
| Request scope | Off-origin, foreign-account, foreign-zone, unreviewed and mutation requests remain refused. The finished GraphQL request must match the pinned document, canonical variable shape, scoped tag and row limit. REST pages and continuation values must fit the reviewed request shape. |
| Provider failures | The tests exercise 429 and 503 pacing, timeouts, truncated and oversized bodies, invalid status, GraphQL partial errors and missing or repeated pages. A truncated uncompressed reply retains the partial byte count and no response digest. |

## Reservation overhead

The same 500-reservation-and-settlement benchmark ran three times per revision in interleaved order on the same
Linux x86_64 machine with Node v22.24.0 and local SQLite. The candidate uses Node's one-shot SHA-256 for buffered rows and checks that the effective request limit is an integer. It preserves the serialized rows, checksums, integrity scans and transactional cap. A separate replay reopened a mainline ledger at 1 of 3 reservations, used the remaining two, then refused the next request.

| Measurement | Main median of three runs | Candidate median of three runs |
| --- | ---: | ---: |
| Reservation p95 | 31.763 ms | 21.416 ms |
| Reserve and settle all 500 | 8,969 ms | 7,656 ms |
| Settled reservations per run | 500 | 500 |
| Ledger size | 110,592 bytes | 110,592 bytes |

The candidate p95 ranged from 12.102 to 32.750 ms. One candidate run was slower than its corresponding main run.
These are local workload measurements. Each 64-read coalescing burst still issued one simulated transport call.

## Reproduce

From `connectors/cloudflare` with the locked dependencies installed:

```sh
npm run registry:drift -- /path/to/cloudflare-api-schemas
node --test tests/A/registry.test.ts tests/A/accounting.test.ts tests/A/transport.test.ts \
  tests/A/reliability.test.ts tests/A/remote.test.ts tests/A/preflight.test.ts \
  tests/A/canary.test.ts tests/A/canary-faults.test.ts
node tests/A/bench/canary-contention.ts 3
node tests/A/bench/limits.ts
npm run check
```

The pressure harness reports elapsed time, successful test count and 64 KiB writes synced in each round. It writes one
private temporary extent repeatedly and removes it on exit. The test clients use injected offline responses. No API token or
Cloudflare account is required.

## Decision and handoff

The proposed live canary remains **blocked** until the account owner names a development account and approved operators,
authorizes the exact GETs, timing and cap, and attaches a fresh least-privilege credential and an independently reviewed host
approval check. Review the current schema comparison, run the preflight with the exact config and shared durable file, and
record the reviewed connector commit. Provider entitlements and responses remain unobserved until a separately approved run.
The default configuration stays off. [Owner checklist](canary-checklist.md)

The local ledger requires a single intact file on one host. Its durable transactions and row integrity checks cover
competing local processes, interruption and accidental damage. Revocation blocks subsequent reservations. An already
reserved exchange may still be in flight. Synchronous SQLite contention can delay the caller until SQLite returns. The
transport deadline prevents a new call after that wait when the configured send window has elapsed. Restored backups and storage split across machines require a
new authorization or a host ledger with stronger continuity. If a valid current ledger cannot be trusted, retire that
authorization. Roll back offline changes by reverting the connector commit while access is disabled. Supersede any active
authorization before changing a live runner revision.
