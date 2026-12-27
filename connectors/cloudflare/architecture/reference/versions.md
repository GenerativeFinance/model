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
| Operation registry | `1526a9317151614b1de1d889ad77473a1c61b4e4ced6fde240a5438027bf2636` | Every result names it |

| Document | Read by this version | Notes |
| --- | --- | --- |
| Tools, results | 1 | A digest per tool is in `contracts/v1/generated/manifest.json` |
| `gefi.cloudflare.plan` | 1, 2 | Version 2 adds steps. Every other version is refused |
| `gefi.cloudflare.canary` | 1 | Off in the template |
| `source-revision`, `inventory-coverage`, `deployment-evidence` | 1 | What one observation proves. See `contracts/v1/evidence.ts` |

`readable(document)` says whether a stored document is read, newer or retired. `compareManifests(before, after)` lists what
changed between two versions of `contracts/v1/generated/manifest.json` and what breaks a caller.
