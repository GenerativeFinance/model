# Cloudflare operation compatibility audit

Refs #59 and #60. Base `c4a217ed5103f66dc2de88c4fdc9a09e3f38c788`.
The matrix compares public source files. Live canary execution remains disabled.

## Compatibility matrix

The connector compared 85 reviewed REST operation IDs against both OpenAPI 4.0.0 documents. The
pinned source is `194ec6f335455631b89ae8d33a1ceb991831076b` (blob
`b24ad92047aa62d5062f567891c8af8225fe2e77`). The newer source is
`490dda2e068126589d065c5746aaf0315f97ff10` (blob
`cf5c2a58e78939214ccbb9a99626d4d37d9dc141`). [Pinned schema](https://github.com/cloudflare/api-schemas/blob/194ec6f335455631b89ae8d33a1ceb991831076b/openapi.json) · [Newer schema](https://github.com/cloudflare/api-schemas/blob/490dda2e068126589d065c5746aaf0315f97ff10/openapi.json)

| Operation group | Count | Compatibility evidence |
| --- | ---: | --- |
| Supported scoped REST | 44 | Reviewed route, effective arguments, provider permission alternatives and response fingerprints match both sources |
| Gated REST | 36 | Same checks pass. These operations still require the existing scope and approval controls |
| Unavailable REST with exact OpenAPI match | 4 | Matching schema supplies no additional authority |
| Containers application list | 1 | The newer schema adds Workers Containers Read and Workers Containers Write. The operation remains unavailable pending review of the approved role and shape |
| Restricted billing usage REST | 1 | Outside the reviewed snapshot. Restricted access remains unverified |
| GraphQL Analytics | 3 | Two supported fixed queries and one gated security query. Official docs describe limit, ordering and filters for paging. Dataset access and cost still require account-specific verification |
| R2 S3 ListObjectsV2 | 1 | The compatibility reference confirms prefix, page size and continuation token. The existing scoped, separately authorized S3 adapter remains required |
| Wrangler evidence | 1 | Local artifact interface with no provider call |

The rate guide gives 1,200 REST requests per five minutes per user or account token, a separate per-IP
limit, and the `Ratelimit`, `Ratelimit-Policy` and `retry-after` header format. The GraphQL
documentation gives 300 queries per five minutes as the default quota, with dataset-specific limits.
Per-process admission can observe a tighter window before send. It cannot count traffic from other clients or IPs.
[REST limits](https://github.com/cloudflare/cloudflare-docs/blob/210b0049bf37704aa47e8f3b156f1bc121e2e11c/src/content/docs/fundamentals/api/reference/limits.mdx)
· [REST quota table](https://github.com/cloudflare/cloudflare-docs/blob/210b0049bf37704aa47e8f3b156f1bc121e2e11c/src/content/partials/fundamentals/api-rate-limits.mdx)
· [GraphQL limits](https://github.com/cloudflare/cloudflare-docs/blob/210b0049bf37704aa47e8f3b156f1bc121e2e11c/src/content/docs/analytics/graphql-api/limits.mdx)
· [GraphQL pagination](https://github.com/cloudflare/cloudflare-docs/blob/210b0049bf37704aa47e8f3b156f1bc121e2e11c/src/content/docs/analytics/graphql-api/features/pagination.mdx)
· [R2 S3 compatibility](https://github.com/cloudflare/cloudflare-docs/blob/210b0049bf37704aa47e8f3b156f1bc121e2e11c/src/content/docs/r2/api/s3/api.mdx)

The read-only product comparison used `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`.
Its canonical Pages project uses the `platform/` build root and `./apps/web/.pages` output. The connector uses account-scoped Pages reads. Product deployment and permissions were not exercised.
[Product configuration](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/wrangler.jsonc#L1-L8)

Generate the full matrix with an operation ID, route, permission, paging mode, state, and schema verdict for
every entry. Exit 1 means that a reviewed operation has blocking drift.

```bash
npm run registry:drift -- /path/to/cloudflare-api-schemas 194ec6f335455631b89ae8d33a1ceb991831076b --matrix
npm run registry:drift -- /path/to/cloudflare-api-schemas 490dda2e068126589d065c5746aaf0315f97ff10 --matrix
```

The registry now fingerprints inherited query and path encoding, including non-default serialization, and
all declared success responses. An operation-level argument still overrides its inherited equivalent. The
pinned snapshot acquired three argument fingerprint changes and the Worker content response fingerprint
for HTTP 200 and 204. Its registry identity is now
`b34404345dee26f346c536d320ae28d8007a43070df6c29ff8200b4d89adb516`.
The previous identity remains historical evidence. An authorization bound to it cannot reuse a ledger
entry under the new identity. A future live canary needs separately reviewed scope and authorization.

Session F owns `docs/reference/tools.md`. Its deterministic reference generator prints the new registry
identity, and the checked-in header still contains the old identity. Session F needs to run
`node docs/reference/generate.ts` from the connector on this branch, review the generated diff, and rerun
the connector check before this registry change is ready. This branch changes neither the handbook
nor the ownership boundary.
