<!-- Written by `npm run generate`. Do not edit. -->

# Operation compatibility

91 operations: 48 supported, 37 gated, 6 unavailable. Compared with the
published schema `194ec6f33545` and SDK 7.5.0. None has been confirmed by a live call.
"Canary" marks what an authorized read-only canary may use.

| Operation | Request | Permission | SDK method | State | Canary | Remarks |
| --- | --- | --- | --- | --- | --- | --- |
| `accounts.list` | `GET /accounts` | not confirmed | `accounts.list` | unavailable | no | The permission is not confirmed. |
| `accounts.get` | `GET /accounts/{account_id}` | Account Settings Read | `accounts.get` | supported | yes |  |
| `zones.list` | `GET /zones` | Zone Zone Read | `zones.list` | supported | yes |  |
| `zones.get` | `GET /zones/{zone_id}` | Zone Read | `zones.get` | supported | yes |  |
| `registrar.registrations.list` | `GET /accounts/{account_id}/registrar/registrations` | not confirmed | `registrar.registrations.list` | unavailable | no | The permission is not confirmed. |
| `accounts.tokens.verify` | `GET /accounts/{account_id}/tokens/verify` | self verify | `accounts.tokens.verify` | supported | yes |  |
| `user.tokens.verify` | `GET /user/tokens/verify` | self verify | `user.tokens.verify` | supported | no |  |
| `workers.scripts.list` | `GET /accounts/{account_id}/workers/scripts` | Workers Metadata Read-Only | `workers.scripts.list` | supported | yes | Cloudflare marks it as legacy; a newer endpoint exists. |
| `workers.settings.get` | `GET /accounts/{account_id}/workers/scripts/{script_name}/settings` | Workers Metadata Read-Only | `workers.scripts.scriptAndVersionSettings.get` | supported | yes | Cloudflare marks it as legacy; a newer endpoint exists. |
| `workers.scripts.content` | `GET /accounts/{account_id}/workers/scripts/{script_name}` | Individual Workers Content Read-Only | `workers.scripts.get` | gated | no | Returns Worker source. Only a digest may leave the connector. Cloudflare marks it as legacy; a newer endpoint exists. |
| `workers.versions.list` | `GET /accounts/{account_id}/workers/scripts/{script_name}/versions` | Workers Metadata Read-Only | `workers.scripts.versions.list` | supported | yes | Cloudflare marks it as legacy; a newer endpoint exists. |
| `workers.versions.get` | `GET /accounts/{account_id}/workers/scripts/{script_name}/versions/{version_id}` | Workers Scripts Read | `workers.scripts.versions.get` | gated | no | Can include bindings and code references. Cloudflare marks it as legacy; a newer endpoint exists. |
| `workers.deployments.list` | `GET /accounts/{account_id}/workers/scripts/{script_name}/deployments` | Workers Metadata Read-Only | `workers.scripts.deployments.list` | supported | yes |  |
| `workers.deployments.get` | `GET /accounts/{account_id}/workers/scripts/{script_name}/deployments/{deployment_id}` | Workers Metadata Read-Only | `workers.scripts.deployments.get` | supported | yes |  |
| `workers.domains.list` | `GET /accounts/{account_id}/workers/domains` | Workers Metadata Read-Only | `workers.domains.list` | supported | yes |  |
| `workers.routes.list` | `GET /zones/{zone_id}/workers/routes` | Workers Routes Read | `workers.routes.list` | supported | yes |  |
| `workers.builds.list` | `GET /accounts/{account_id}/builds/workers/{external_script_id}/builds` | Workers CI Read | none | supported | yes |  |
| `pages.projects.list` | `GET /accounts/{account_id}/pages/projects` | Pages Metadata Read | `pages.projects.list` | supported | yes |  |
| `pages.deployments.list` | `GET /accounts/{account_id}/pages/projects/{project_name}/deployments` | Pages Metadata Read | `pages.projects.deployments.list` | supported | yes |  |
| `pages.deployments.get` | `GET /accounts/{account_id}/pages/projects/{project_name}/deployments/{deployment_id}` | Pages Metadata Read | `pages.projects.deployments.get` | supported | yes |  |
| `d1.databases.list` | `GET /accounts/{account_id}/d1/database` | D1 Metadata Read | `d1.database.list` | supported | yes |  |
| `d1.databases.get` | `GET /accounts/{account_id}/d1/database/{database_id}` | D1 Metadata Read | `d1.database.get` | supported | yes |  |
| `d1.query.read` | `POST /accounts/{account_id}/d1/database/{database_id}/query` | D1 Read | `d1.database.query` | gated | no | A query endpoint. Only reviewed schema templates may use it. |
| `r2.buckets.list` | `GET /accounts/{account_id}/r2/buckets` | Workers R2 Storage Metadata Read | `r2.buckets.list` | supported | yes | List leaves out: `default_jurisdiction_only`. |
| `r2.buckets.get` | `GET /accounts/{account_id}/r2/buckets/{bucket_name}` | not confirmed | `r2.buckets.get` | unavailable | no | The permission is not confirmed. |
| `kv.namespaces.list` | `GET /accounts/{account_id}/storage/kv/namespaces` | Workers KV Storage Metadata Read | `kv.namespaces.list` | supported | yes |  |
| `kv.keys.list` | `GET /accounts/{account_id}/storage/kv/namespaces/{namespace_id}/keys` | Workers KV Storage Read | `kv.namespaces.keys.list` | supported | no |  |
| `queues.list` | `GET /accounts/{account_id}/queues` | Queues Metadata Read | `queues.list` | supported | yes |  |
| `queues.get` | `GET /accounts/{account_id}/queues/{queue_id}` | Queues Metadata Read | `queues.get` | supported | yes |  |
| `queues.consumers.list` | `GET /accounts/{account_id}/queues/{queue_id}/consumers` | Queues Metadata Read | `queues.consumers.list` | supported | yes |  |
| `durable_objects.namespaces.list` | `GET /accounts/{account_id}/workers/durable_objects/namespaces` | Workers Metadata Read-Only | `durableObjects.namespaces.list` | supported | yes |  |
| `vectorize.indexes.list` | `GET /accounts/{account_id}/vectorize/v2/indexes` | Vectorize Read | `vectorize.indexes.list` | supported | yes |  |
| `ai.models.list` | `GET /accounts/{account_id}/ai/models/search` | Workers AI Metadata Read | `ai.models.list` | supported | yes |  |
| `ai_gateway.gateways.list` | `GET /accounts/{account_id}/ai-gateway/gateways` | AI Gateway Metadata Read | `aiGateway.list` | supported | yes |  |
| `workflows.list` | `GET /accounts/{account_id}/workflows` | Workers Metadata Read-Only | `workflows.list` | supported | yes |  |
| `containers.applications.list` | `GET /accounts/{account_id}/containers/applications` | not confirmed | `containers.applications.list` | unavailable | no | The permission is not confirmed. |
| `dns.records.list` | `GET /zones/{zone_id}/dns_records` | DNS Read | `dns.records.list` | supported | yes |  |
| `dns.records.get` | `GET /zones/{zone_id}/dns_records/{dns_record_id}` | DNS Read | `dns.records.get` | supported | yes |  |
| `zones.settings.get` | `GET /zones/{zone_id}/settings/{setting_id}` | Zone Settings Read | `zones.settings.get` | supported | yes |  |
| `zones.rulesets.list` | `GET /zones/{zone_id}/rulesets` | Zone WAF Read | `rulesets.list` | supported | yes |  |
| `zones.rulesets.entrypoint` | `GET /zones/{zone_id}/rulesets/phases/{ruleset_phase}/entrypoint` | Zone WAF Read | `rulesets.phases.get` | supported | yes |  |
| `zones.rulesets.get` | `GET /zones/{zone_id}/rulesets/{ruleset_id}` | Zone WAF Read | `rulesets.get` | supported | yes |  |
| `accounts.rulesets.list` | `GET /accounts/{account_id}/rulesets` | Account WAF Read | `rulesets.list` | supported | yes |  |
| `accounts.rulesets.get` | `GET /accounts/{account_id}/rulesets/{ruleset_id}` | Account WAF Read | `rulesets.get` | supported | yes |  |
| `access.apps.list` | `GET /accounts/{account_id}/access/apps` | Access: Apps Read | `zeroTrust.access.applications.list` | supported | yes |  |
| `access.policies.list` | `GET /accounts/{account_id}/access/policies` | Access: Policies Read | `zeroTrust.access.policies.list` | supported | yes |  |
| `gateway.rules.list` | `GET /accounts/{account_id}/gateway/rules` | Zero Trust Read | `zeroTrust.gateway.rules.list` | supported | yes |  |
| `api_gateway.configuration.get` | `GET /zones/{zone_id}/api_gateway/configuration` | Domain API Gateway Read | `apiGateway.configurations.get` | supported | yes |  |
| `api_gateway.operations.list` | `GET /zones/{zone_id}/api_gateway/operations` | Domain API Gateway Read | `apiGateway.operations.list` | supported | yes |  |
| `accounts.audit.list` | `GET /accounts/{account_id}/logs/audit` | Audit Logs Read | `accounts.logs.audit.list` | supported | no |  |
| `workers.telemetry.query` | `POST /accounts/{account_id}/workers/observability/telemetry/query` | Workers Observability Write | `workers.observability.telemetry.query` | gated | no | Issue #60 found write roles only. The pinned schema now also lists read roles, which needs a review. |
| `queues.metrics.get` | `GET /accounts/{account_id}/queues/{queue_id}/metrics` | Queues Metadata Read | `queues.getMetrics` | supported | yes |  |
| `billing.history.list` | `GET /accounts/{account_id}/billing/history` | Billing Read | `billing.history.list` | gated | no | Needs an explicit billing grant. |
| `billing.subscriptions.list` | `GET /accounts/{account_id}/subscriptions` | Billing Read | `accounts.subscriptions.get` | gated | no | Needs an explicit billing grant. |
| `workers.versions.create` | `POST /accounts/{account_id}/workers/scripts/{script_name}/versions` | Workers Scripts Write | `workers.scripts.versions.create` | gated | no | Changes are off by default. Cloudflare marks it as legacy; a newer endpoint exists. |
| `workers.deployments.create` | `POST /accounts/{account_id}/workers/scripts/{script_name}/deployments` | Workers Scripts Write | `workers.scripts.deployments.create` | gated | no | Changes are off by default. |
| `workers.settings.edit` | `PATCH /accounts/{account_id}/workers/scripts/{script_name}/settings` | Workers Scripts Write | `workers.scripts.scriptAndVersionSettings.edit` | gated | no | Changes are off by default. Cloudflare marks it as legacy; a newer endpoint exists. |
| `workers.secrets.put` | `PUT /accounts/{account_id}/workers/scripts/{script_name}/secrets` | Workers Scripts Write | `workers.scripts.secrets.update` | gated | no | Changes are off by default. |
| `workers.routes.create` | `POST /zones/{zone_id}/workers/routes` | Workers Routes Write | `workers.routes.create` | gated | no | Changes are off by default. |
| `workers.routes.update` | `PUT /zones/{zone_id}/workers/routes/{route_id}` | Workers Routes Write | `workers.routes.update` | gated | no | Changes are off by default. |
| `workers.domains.put` | `PUT /accounts/{account_id}/workers/domains` | Workers Scripts Write | `workers.domains.update` | gated | no | Changes are off by default. |
| `d1.databases.create` | `POST /accounts/{account_id}/d1/database` | D1 Write | `d1.database.create` | gated | no | Changes are off by default. |
| `d1.databases.edit` | `PATCH /accounts/{account_id}/d1/database/{database_id}` | D1 Write | `d1.database.edit` | gated | no | Changes are off by default. |
| `d1.query.write` | `POST /accounts/{account_id}/d1/database/{database_id}/query` | D1 Write | `d1.database.query` | gated | no | Changes are off by default. |
| `r2.buckets.create` | `POST /accounts/{account_id}/r2/buckets` | Workers R2 Storage Write | `r2.buckets.create` | gated | no | Changes are off by default. |
| `r2.buckets.edit` | `PATCH /accounts/{account_id}/r2/buckets/{bucket_name}` | not confirmed | `r2.buckets.edit` | unavailable | no | The permission is not confirmed. |
| `kv.namespaces.create` | `POST /accounts/{account_id}/storage/kv/namespaces` | Workers KV Storage Write | `kv.namespaces.create` | gated | no | Changes are off by default. |
| `kv.namespaces.update` | `PUT /accounts/{account_id}/storage/kv/namespaces/{namespace_id}` | Workers KV Storage Write | `kv.namespaces.update` | gated | no | Changes are off by default. |
| `queues.create` | `POST /accounts/{account_id}/queues` | Queues Write | `queues.create` | gated | no | Changes are off by default. |
| `queues.edit` | `PATCH /accounts/{account_id}/queues/{queue_id}` | Queues Write | `queues.edit` | gated | no | Changes are off by default. |
| `queues.consumers.create` | `POST /accounts/{account_id}/queues/{queue_id}/consumers` | Queues Write | `queues.consumers.create` | gated | no | Changes are off by default. |
| `dns.records.create` | `POST /zones/{zone_id}/dns_records` | DNS Write | `dns.records.create` | gated | no | Changes are off by default. |
| `dns.records.edit` | `PATCH /zones/{zone_id}/dns_records/{dns_record_id}` | DNS Write | `dns.records.edit` | gated | no | Changes are off by default. |
| `zones.settings.edit` | `PATCH /zones/{zone_id}/settings/{setting_id}` | Zone Settings Write | `zones.settings.edit` | gated | no | Changes are off by default. |
| `zones.rulesets.update` | `PUT /zones/{zone_id}/rulesets/{ruleset_id}` | Zone WAF Write | `rulesets.update` | gated | no | Changes are off by default. |
| `accounts.rulesets.update` | `PUT /accounts/{account_id}/rulesets/{ruleset_id}` | Account WAF Write | `rulesets.update` | gated | no | Changes are off by default. |
| `access.apps.update` | `PUT /accounts/{account_id}/access/apps/{app_id}` | Access: Apps Write | `zeroTrust.access.applications.update` | gated | no | Changes are off by default. |
| `access.policies.update` | `PUT /accounts/{account_id}/access/policies/{policy_id}` | Access: Policies Write | `zeroTrust.access.policies.update` | gated | no | Changes are off by default. |
| `dns.records.delete` | `DELETE /zones/{zone_id}/dns_records/{dns_record_id}` | DNS Write | `dns.records.delete` | gated | no | Changes are off by default. Short answer (`result_only`). |
| `workers.routes.delete` | `DELETE /zones/{zone_id}/workers/routes/{route_id}` | Workers Routes Write | `workers.routes.delete` | gated | no | Changes are off by default. |
| `workers.scripts.delete` | `DELETE /accounts/{account_id}/workers/scripts/{script_name}` | Workers Scripts Write | `workers.scripts.delete` | gated | no | Changes are off by default. Cloudflare marks it as legacy; a newer endpoint exists. |
| `d1.databases.delete` | `DELETE /accounts/{account_id}/d1/database/{database_id}` | D1 Write | `d1.database.delete` | gated | no | Changes are off by default. |
| `r2.buckets.delete` | `DELETE /accounts/{account_id}/r2/buckets/{bucket_name}` | Workers R2 Storage Write | `r2.buckets.delete` | gated | no | Changes are off by default. |
| `kv.namespaces.delete` | `DELETE /accounts/{account_id}/storage/kv/namespaces/{namespace_id}` | Workers KV Storage Write | `kv.namespaces.delete` | gated | no | Changes are off by default. |
| `queues.delete` | `DELETE /accounts/{account_id}/queues/{queue_id}` | Queues Write | `queues.delete` | gated | no | Changes are off by default. Short answer (`no_result`). |
| `graphql.workers.invocations` | `POST /graphql` | Account Analytics Read | none | supported | yes |  |
| `graphql.d1.analytics` | `POST /graphql` | Account Analytics Read | none | supported | yes |  |
| `graphql.zones.firewall_events` | `POST /graphql` | Account Analytics Read | none | gated | no | Security events need an explicit sensitive-view grant and a dataset check. |
| `r2.objects.list` | `GET ListObjectsV2` | Object Read only | none | supported | no |  |
| `billing.usage.get` | `GET /accounts/{account_id}/billable/usage` | Billing Read | none | unavailable | no | Restricted alpha. Access and version are not confirmed. |
| `wrangler.release.evidence` | `GET local evidence` | local evidence | none | supported | no |  |

## Not registered

These stay unavailable until a person adds a reviewed row.

| Request | Asked for | Why not |
| --- | --- | --- |
| `PUT /accounts/{account_id}/queues/{queue_id}/consumers/{consumer_id}` | Change a queue consumer | It changes resources and has no row in the operation matrix of issue #60. |
| `DELETE /accounts/{account_id}/queues/{queue_id}/consumers/{consumer_id}` | Remove a queue consumer | It changes resources and has no row in the operation matrix of issue #60. |
| `DELETE /accounts/{account_id}/workers/domains/{domain_id}` | Remove a custom domain | It changes resources and has no row in the operation matrix of issue #60. |
| `GET /accounts/{account_id}/workers/workers/{worker_id}/versions` | Successor of the version list, which Cloudflare marks as legacy | Its answer and its Worker identifier differ from the reviewed operation. |
| `POST /accounts/{account_id}/workers/workers/{worker_id}/versions` | Successor of the version upload, which Cloudflare marks as legacy | It changes resources and has no row in the operation matrix of issue #60. |
| `GET /accounts/{account_id}/workers/scripts/{script_name}/subdomain` | Whether a Worker has a public preview address | Not reviewed. The schema accepts `Workers Metadata Read-Only` and marks the endpoint as legacy. Prepared in `registry/proposals.ts`. |
| `GET /accounts/{account_id}/r2/buckets/{bucket_name}/domains/managed` | Whether a bucket has a public address | The published schema names an internal scope and no token permission that grants it. Prepared in `registry/proposals.ts`. |
| `GET /accounts/{account_id}/r2/buckets/{bucket_name}/domains/custom` | Custom domains of a bucket. `/custom_domains` is deprecated | The published schema names an internal scope and no token permission that grants it. Prepared in `registry/proposals.ts`. |
| `GET /accounts/{account_id}/r2/buckets/{bucket_name}/cors` | Which sites may read a bucket from a browser | The published schema names no permission for it. Prepared in `registry/proposals.ts`. |
| Durable Object `migrations` or `exports` in an upload | Create, rename or delete a Durable Object class | A version upload cannot carry it, and no earlier version can be restored across it. |

## Prepared for a review

Not registered and not callable. Each has a recorded schema, a reader for its answer and a test with an offline answer.

| Proposed operation | Permission in the schema | Internal scope | To settle first |
| --- | --- | --- | --- |
| `workers.subdomain.get` | Workers Metadata Read-Only | none named | Cloudflare marks this endpoint as legacy for its clients. Is the newer `workers/workers/{worker_id}` to be reviewed instead? |
| `r2.domains.managed.get` | none named | `com.cloudflare.edge.r2.bucket.read` | Which token permission grants it? The schema names none, and the documentation lists only `Workers R2 Storage Read`, which also opens the objects. A bucket in a jurisdiction needs the header `cf-r2-jurisdiction`. Without it the answer may be about no bucket or another one. |
| `r2.domains.custom.list` | none named | `com.cloudflare.edge.r2.bucket.read` | Which token permission grants it? The schema names none, and the documentation lists only `Workers R2 Storage Read`, which also opens the objects. A bucket in a jurisdiction needs the header `cf-r2-jurisdiction`. Without it the answer may be about no bucket or another one. The schema has no paging. Is the list always complete? |
| `r2.cors.get` | none named | none named | Which token permission grants it? The schema names none, and the documentation lists only `Workers R2 Storage Read`, which also opens the objects. A bucket in a jurisdiction needs the header `cf-r2-jurisdiction`. Without it the answer may be about no bucket or another one. What does a bucket without rules answer? The schema does not require `rules`, so an answer without it is refused here. |
