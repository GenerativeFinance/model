# Provider review, 2026-12-25

Sources: `cloudflare/api-schemas` `194ec6f`, the public documentation `cloudflare/cloudflare-docs` `f49b5fc`, SDK 7.5.0. Nothing
here comes from a live call. The register of all operations is `architecture/reference/compatibility.md`.

| Question | Finding | What the connector does |
| --- | --- | --- |
| `bindings_inherit` | `strict` takes bindings from the newest upload, not from the deployed version. Only `latest` can be named | Releases send `strict` and require that the newest upload is the serving version. Another version is refused |
| Deployment versions | One or two versions per deployment, and shares may be fractions. Only the 100 newest versions can be deployed, and versions older than 30 days may be gone | Plans use whole percents. An observed fraction is kept exactly. A rollback to a missing version fails at the provider |
| `force` | Skips Cloudflare's check that secrets changed since a version, or that a Worker is still in use | Refused |
| Names | Worker names may start with `_` | Accepted |
| Queue consumers | `PUT` creates or replaces. `PUT` and `DELETE` on a consumer exist | Not registered, unavailable |
| Custom domains | `PUT` creates or replaces. `environment` is deprecated. `enabled` and `previews_enabled` are new. `DELETE` exists | Removal is not registered. The new fields are not in our answers yet |
| Durable Objects | Class changes (`migrations`, `exports`) cannot be part of a version upload, and no version before such a change can be restored | Refused in uploads |
| Permissions | The schema names none for `accounts.list`, single R2 buckets and containers. It now names `Registrar Domains Read` for registrations | All stay unavailable until a person confirms a permission. Where the schema lists several permissions, the register keeps the one that issue #60 names |
| Paging | Custom domains and Gateway rules take no page arguments, but report totals | A gap is reported when there is more |
| Jurisdiction | The R2 list covers the default jurisdiction only | Named as a blind spot, never treated as proof that a bucket is gone |
| Envelopes | `queues.delete` has no `result`, `dns.records.delete` has no `success` | Both accepted, for these operations only |
| Legacy marks | Eight Worker operations are marked as legacy in favour of `/workers/workers/{worker_id}/versions` | Still used. A change of the mark now shows up as drift |
| Deprecation notices | 173 requests are named in the published notices, 13 of them registered here. All 13 are replacements, or only lose a field: `settings.default_nameservers` of an account, Mirage in a ruleset, changing the type of a DNS record. No registered operation is being retired | We neither read nor send any of these. Replacement routes are the ones in use |
| Rate limits | 1,200 REST requests in five minutes per user, dashboard use included, 200 a second per IP, GraphQL at most 320 | The connector stops at 1,200 and 300 per credential. It cannot see what the same user sends elsewhere, so 429 stays possible and is obeyed |
| Query and path arguments | Their types and allowed values were not part of the reviewed snapshot | They are now, as digests. Imported again from the same commit: nothing else changed |

Unresolved without a live, authorized check: whether each permission is enough, plan limits of zone settings, `sampleInterval`
in Worker metrics, and the multipart format of an upload.
