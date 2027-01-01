<!-- Written by `npm run generate`. Do not edit. -->

# Versions that belong together

| Part | Version | Where it is pinned |
| --- | --- | --- |
| Package | 0.1.0 | `package.json` |
| Node | >=22.18.0 <25 | `package.json` |
| TypeScript | 7.1.2 | `package-lock.json` |
| zod | 4.6.7 | `package-lock.json` |
| Official Cloudflare SDK | 7.5.0 | `package-lock.json` |
| Provider API version sent with each request | 2026-12-24 | `registry/registry.ts` |
| Published schema | `194ec6f335455631b89ae8d33a1ceb991831076b` | `registry/operations/snapshot.v1.json` |
| Operation registry | `b34404345dee26f346c536d320ae28d8007a43070df6c29ff8200b4d89adb516` | Every result names it |

| Document | Read by this version |
| --- | --- |
| `gefi.cloudflare.tools` | 1 |
| `gefi.cloudflare.result` | 1 |
| `gefi.cloudflare.plan` | 1, 2 |
| `gefi.cloudflare.canary` | 1 |
| `gefi.cloudflare.canary-evidence` | 1 |
| `gefi.cloudflare.operations` | 1 |
| `gefi.cloudflare.catalogue` | 1 |
| `gefi.cloudflare.source-revision` | 1 |
| `gefi.cloudflare.inventory-coverage` | 1 |
| `gefi.cloudflare.deployment-evidence` | 1 |

`readable(document)` says whether a stored document is read, newer or retired. `compareManifests(before, after)` lists what
changed between two versions of `contracts/v1/generated/manifest.json` and what breaks a caller. Accepted version names still need runtime schema validation.

A changed operation identity invalidates existing continuations and canary approvals. Use a newly reviewed authorization
after checking the old ledger's remaining budget. Its records remain available for the original approval.
