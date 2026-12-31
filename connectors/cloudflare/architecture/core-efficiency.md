# Connector core efficiency

Refs #59, #60, #61 and #118. Evidence is synthetic (`integration: mock`). Base
`59b3665228520b40cd794d520a2095be311fb071`. Profiled candidate `60c1accb3878afe4e1e1e1ab6b6a0f37b60bd7de`.
The follow-up preserves the wire register identity. Node 22.24.0, Linux x86-64 on a shared AMD EPYC
9V74 host. No provider calls, account data or credentials were used.

## Reproduce

From `connectors/cloudflare`, install the pinned packages and build. Run the same workload in a
detached baseline worktree and the candidate; copy only the new benchmark driver to the baseline.
Alternate three runs of each commit while other checks are idle.

```bash
npm ci --ignore-scripts
npm run build
node tests/A/bench/efficiency.ts
npm run bench
node --cpu-prof --cpu-prof-dir=/path/to/local/results tests/A/bench/efficiency.ts
node tests/A/bench/canary-contention.ts 3
npm run registry:drift -- /path/to/cloudflare-api-schemas 194ec6f335455631b89ae8d33a1ceb991831076b
npm run registry:drift -- /path/to/cloudflare-api-schemas e4aa4bb26d48b0433245e61b439c281206375992
```

The driver measures per-result time, simulated retry send counts and bytes, and reserve-through-settlement
time in a new SQLite file. The broader benchmark exercises five pages and larger scoped lists. The retry
clock advances without real backoff waits. CPU profile samples concentrated in SQLite calls, checksum
verification and ledger history reads. The lookup already uses a map. The schema reader now indexes
reviewed operations once while compiling the register.

## Measurements

Medians of the per-run p95 values, from three alternating baseline and candidate runs:

| Workload | Base p95 | Candidate p95 |
| --- | ---: | ---: |
| Operation map lookup | 0.092 µs | 0.095 µs |
| Input validation | 5.41 µs | 5.70 µs |
| Result serialization | 19.37 µs | 21.58 µs |
| Python result envelope projection | 62.91 µs | 81.33 µs |
| Mock dispatch without a retry | 1.18 ms | 2.05 ms |
| Mock dispatch with one retry | 1.34 ms | 1.55 ms |
| Identifier guard, 1,000 assigned resources | 41.92 µs | 12.65 µs |
| Identifier guard, 10,000 assigned resources | 500.47 µs | 34.57 µs |
| Durable reserve through settlement, 50 sends | 7.98 ms | 14.33 ms |
| Durable reserve through settlement, 500 sends | 23.11 ms | 18.09 ms |

The 500-send run took 6.04 seconds on the median baseline and 4.61 seconds on the candidate. Every run
settled exactly 500 sends in a 151,552-byte ledger, and the next attempted send was refused. The baseline
and candidate both retrieved 500 scoped rows in five requests. One final 100-of-10,000 listing run
measured 4.70 ms p50 and 13.80 ms p99, with 489 KiB retained heap after garbage collection.

Microbenchmarks and the 50-send run varied across the two measurement series. The latter was faster in
the first three pairs and slower in the repeat above. Serialization, validation, and retry overhead
showed no consistent improvement. The remaining ledger cost includes a database integrity check and
verification of the authorization's bounded history on every reserve.

## Compatibility and failure controls

- The operation digest binds the reviewed schemas and effective runtime routing, permissions, pagination,
  request and response types, and query rules. Unknown snapshot versions and duplicate operation IDs fail
  validation. Operation-level OpenAPI parameters override path defaults. The operation compatibility
  reference and readable-version table derive from the existing registry and contract definitions.
- The reviewed OpenAPI commit has zero drift. The compared revision names Workers Containers Read and
  Workers Containers Write as new permission alternatives. The Containers operation stays unavailable
  pending review and entitlement evidence. [Compared schema](https://github.com/cloudflare/api-schemas/tree/e4aa4bb26d48b0433245e61b439c281206375992)
- The connector gives the gateway an advisory canary check before requesting credentials. Dispatch validates
  scope and reserves atomically with the existing SQLite integrity and per-record checksum checks. A stop,
  denied operation or spent budget refuses before network dispatch. The cap remains shared across restart
  and concurrent clients. Output identifier checks index normal identifiers and still refuse embedded
  identifiers and sensitive text.
- An unpaged provider list binds continuation to the scoped projection, including values. A changed
  visible row makes the cursor stale. Changes in unassigned rows do not affect the cursor. A complete
  one-page response avoids calculating a continuation revision. Lists without a registered blind spot
  skip the full pass over assigned resources.
- The TypeScript controller bridge accepts `cloudflare.v1` and legacy `1`. Its v1 argument rules use the
  existing tool definitions. Changed operations, job stop, incident submission and incompatible versions
  fail before dispatch. The current Python MCP client projection is owned by Session F. Its separate
  partial-result follow-up is [recorded in PR #293](https://github.com/GenerativeFinance/model/pull/293#issuecomment-8243828862).

The unchanged registry retains its exact published v1 identity. The historical alias covers only the
full fingerprint of that registry. Future schema or dispatch changes get a new identity and require a
new cursor and independently reviewed canary authorization. A continuation issued for an unpaged list
by an earlier connector can return `source_changed` after the upgrade. Restart that list without the
cursor. Preserve the ledger and its spent count across upgrades and rollback. Roll back by reverting
the connector changes and regenerating its references.

A live canary requires an approved development account, trusted host approval binding and independent
review. Qualification also needs provider entitlement and latency evidence from that authorized account.
