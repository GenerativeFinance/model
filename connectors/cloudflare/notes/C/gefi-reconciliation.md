# GeFi: intended infrastructure

Read from [`GenerativeFinance/gefi`](https://github.com/GenerativeFinance/gefi/tree/a81d26931d59006789e1157a0260df00c39da205/) at `a81d26931d59006789e1157a0260df00c39da205`, git blobs only. Nothing there was run or changed.

**This describes files, not Cloudflare.** Whether any of it is deployed is `not_run`: no account was read.

```bash
GEFI_REPO=<clone> node --test tests/C/gefi/reconcile.test.ts
```

The graph has 215 nodes and 401 edges, each with a path, a line and the commit. The profile, with the file list and the
roles, is in `tests/C/gefi/profile.ts`, outside the library.

## Worth fixing before the next deployment

| Finding | Evidence |
| --- | --- |
| **The API binds Workers under names that the workflow does not create.** `prod`, `staging`, `eu` and `us` bind service `gefi-auth` or `gefi-compliance` with a separate `environment` key. Wrangler 4.177.0 deploys each environment as its own Worker, `gefi-auth-prod` for example, and its schema asks for that full name and has no `environment` key here. What Cloudflare does with the old form was not tested. The graph draws no edge for these eight bindings and marks them ambiguous | [api/wrangler.jsonc:88](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L88), [api/wrangler.jsonc:59](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L59), [api/wrangler.jsonc:113](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L113), [api/wrangler.jsonc:136](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L136), [workflows/deploy-cloudflare.yml:262](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/.github/workflows/deploy-cloudflare.yml#L262) |
| **One placeholder stands for two databases.** API and compliance share `REPLACE_WITH_PROD_DB_ID`, `REPLACE_WITH_STAGING_DB_ID` and the two KV placeholders, although their databases have different names. Replacing them all at once would point both at one store | [api/wrangler.jsonc:82](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L82), [compliance/wrangler.jsonc:61](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/compliance/wrangler.jsonc#L61), [api/wrangler.jsonc:53](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L53), [compliance/wrangler.jsonc:45](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/compliance/wrangler.jsonc#L45) |
| **EU residency is only a label.** `gefi-api-eu` sets `WORKER_REGION` to `eu`, but no database or bucket declares a jurisdiction, and the Worker has no placement. It also binds the compliance Worker, which says `us` | [api/wrangler.jsonc:99](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L99), [api/wrangler.jsonc:107](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L107), [api/wrangler.jsonc:114](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L114), [compliance/wrangler.jsonc:56](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/compliance/wrangler.jsonc#L56) |
| **18 real identifiers are still placeholders** in environments other than local development | [api/wrangler.jsonc:82](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L82), [compliance/wrangler.jsonc:61](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/compliance/wrangler.jsonc#L61), [api/wrangler.toml:186](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/playground/apps/api/wrangler.toml#L186) |

## Not declared

| Finding | Evidence |
| --- | --- |
| The API source uses an `AI` binding that no environment declares | [marketplace/runs.ts:262](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/src/handlers/marketplace/runs.ts#L262) |
| The web Worker reads `ASSETS`, which no environment declares | [src/index.ts:39](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/web/src/index.ts#L39) |
| `staging.gefi.io` is used in variables of four configurations. No route or custom domain declares it | [api/wrangler.jsonc:48](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L48), [compliance/wrangler.jsonc:42](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/compliance/wrangler.jsonc#L42) |
| `REGIONAL_EU`, `REGIONAL_US` and `API_TOPOLOGY` are missing in some API environments. This may be on purpose, since only the edge forwards | [handlers/readiness.ts:125](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/src/handlers/readiness.ts#L125) |
| Three Workers read values that no file declares. Secrets set by hand leave no trace in files, so this is a list to check, not a fault | [federation/rewards.ts:21](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/src/handlers/federation/rewards.ts#L21), [middleware/auth.ts:16](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/playground/apps/api/src/middleware/auth.ts#L16) |

## Names, ownership and unused definitions

| Finding | Evidence |
| --- | --- |
| `prod` in `infrastructure/`, `production` in the playground | [auth/wrangler.jsonc:12](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/auth/wrangler.jsonc#L12), [api/wrangler.toml:178](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/playground/apps/api/wrangler.toml#L178) |
| Two projects are called `gefi`: the canonical Pages project and a legacy Jekyll Worker | [platform/wrangler.jsonc:3](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/wrangler.jsonc#L3), [wrangler.jsonc:4](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/wrangler.jsonc#L4) |
| `gefi-api-eu` and `gefi-api-us` set `ENVIRONMENT` to `prod` | [api/wrangler.jsonc:98](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L98), [api/wrangler.jsonc:121](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L121) |
| No workflow deploys the `web` Worker or the playground API | [web/wrangler.jsonc:26](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/web/wrangler.jsonc#L26), [api/wrangler.toml:178](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/playground/apps/api/wrangler.toml#L178) |
| The intelligence collector, indexer and reader are specified and marked `unprovisioned` | [intelligence/isolation.v1.json:35](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/isolation.v1.json#L35), [intelligence/isolation.v1.json:189](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/isolation.v1.json#L189), [intelligence/isolation.v1.json:202](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/isolation.v1.json#L202) |

## Answers for an operator

| Question | Answer from the files |
| --- | --- |
| Which Workers depend on `gefi-api-prod` (D1)? | `gefi-api-prod` |
| Which Workers depend on `gefi-compliance-prod` (D1)? | `gefi-compliance-prod`. The answer is `partial`: the API probably uses it too, but its bindings are the ambiguous ones above |
| Which files change before moving `gefi-api-prod-eu`? | The API configuration (`default`, `eu`, and `prod`, which binds the EU Worker) and the deploy workflow |
| Which queues have no consumer? | The three playground dead-letter queues. That is normal if a person drains them |

## Limits

- Resources are matched by name and variable names, with text patterns for source code. Computed names are not seen.
- The files name no account. `product` and `intelligence` are labels from the documents.
- The Pages project `gefi-pr-previews` and its settings are described in a README only, so it is not in the graph.
- `compareIntent` can compare this graph with a scan. That was tested with invented data only.
