# Cloudflare transport admission and accounting audit

Refs #61, #118 and #161. Base `c4a217ed5103f66dc2de88c4fdc9a09e3f38c788`.
The transport and accounting evidence in this report is synthetic (`integration: mock`).
Live canary execution remains disabled. The operation compatibility audit is independently reviewable.

## Reproduced transport and accounting behavior

- A declared last numbered page ends traversal. A mismatched page number is retried as an interrupted
  response. Changing page counts or record totals inconsistent with the final page leave coverage partial.
- Continuations carry the last 32 returned scoped identities as short digests. Overlap in that window is
  withheld and reported as a source change. Older overlap can go undetected. A provider token that
  cannot fit in the public continuation leaves the scoped results partial with a coverage gap.
- A known rate wait beyond the deadline is refused before asking for credentials. The final rate and cost
  claims are taken immediately before dispatch, after authority and any mutation preconditions were checked.
  The tests cover tighter headers arriving while another call is waiting for credentials, retry timing,
  shared usage, and interruption. Requests already sent when the provider tightens a limit still count.
- SQLite reservation still checks database integrity and every active authorization row under its write
  transaction. Preflight can inspect the same verified rows without building an evidence history. The
  ledger keeps its existing checksum representation, monotonic reservation count and conservative
  accounting of unresolved requests. It is local to one machine. Old-file rollback remains outside the
  ledger's detection boundary, and evidence must be retained for review.

## Paired offline benchmark

Run `node tests/A/bench/stage2.ts` from the connector. Copy this driver to a clean checkout of the base
commit and use the same pinned packages. The pagination fixture returns 60 scoped rows on three pages
with an explicit page count and no total record count. The ledger fixture seeds 450 active settled
requests and between 0 and 25,000 requests belonging to older authorizations, then measures 50 complete
mock exchanges including preflight, reservation, and settlement. Every ledger run reaches exactly 500
reservations for the active authorization and refuses the next send.

Three alternating runs per arm, 50 measured attempts per workload per run. Values are medians of the
per-run percentiles on shared Linux x86-64 with Node 22.24.0. Repository suites were idle for this replay.

| Workload | Base p50 | Audit p50 | Base p95 | Audit p95 | Sends, base → audit |
| --- | ---: | ---: | ---: | ---: | ---: |
| Numbered traversal, 60 scoped rows | 2.988 ms | 3.082 ms | 7.461 ms | 6.919 ms | 200 → 150 |
| Accounting, no unrelated history | 26.739 ms | 15.031 ms | 51.076 ms | 24.815 ms | 50 → 50 |
| Accounting, 5,000 historical requests | 28.621 ms | 16.184 ms | 41.365 ms | 36.594 ms | 50 → 50 |
| Accounting, 25,000 historical requests | 43.100 ms | 34.461 ms | 66.461 ms | 49.477 ms | 50 → 50 |

The pagination p50 changed little in this replay. The no-history accounting p95 varied in earlier runs.
File sizes were identical between arms at 143,360, 1,409,024 and 6,586,368 bytes. Paginated response
bodies totaled 157,650 and 154,200 bytes.

The transport made 25% fewer sends and read 2.2% fewer bytes in this fixture. The integrity scan still
covers the entire database per reservation, so historical rows continue to raise latency. No benchmark
qualifies a live rate limit, Cloudflare account, credential, or provider result.

The official documentation confirms 1,200 REST requests per five minutes per user or account token
and defines the rate-limit headers. Per-process admission can observe a tighter window before send.
It cannot count traffic from other clients or IPs.
[REST rate-limit headers](https://github.com/cloudflare/cloudflare-docs/blob/210b0049bf37704aa47e8f3b156f1bc121e2e11c/src/content/docs/fundamentals/api/reference/limits.mdx)
· [REST quota table](https://github.com/cloudflare/cloudflare-docs/blob/210b0049bf37704aa47e8f3b156f1bc121e2e11c/src/content/partials/fundamentals/api-rate-limits.mdx)
