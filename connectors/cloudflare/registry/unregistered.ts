/**
 * Provider operations that somebody asked for and that this version does not have. Each stays unavailable until a person
 * adds a reviewed row to `operations/reviewed.ts`. The connector refuses them like every other unknown name.
 */
export interface Unregistered {
  readonly request: string;
  readonly need: string;
  readonly reason: string;
}
const WRITE = "It changes resources and has no row in the operation matrix of issue #60.";
const NO_GROUP = "The published schema names an internal scope and no token permission that grants it.";
const PREPARED = "Prepared in `registry/proposals.ts`.";
export const UNREGISTERED: readonly Unregistered[] = [
  { request: "PUT /accounts/{account_id}/queues/{queue_id}/consumers/{consumer_id}", need: "Change a queue consumer", reason: WRITE },
  { request: "DELETE /accounts/{account_id}/queues/{queue_id}/consumers/{consumer_id}", need: "Remove a queue consumer", reason: WRITE },
  { request: "DELETE /accounts/{account_id}/workers/domains/{domain_id}", need: "Remove a custom domain", reason: WRITE },
  { request: "GET /accounts/{account_id}/workers/workers/{worker_id}/versions", need: "Successor of the version list, which Cloudflare marks as legacy", reason: "Its answer and its Worker identifier differ from the reviewed operation." },
  { request: "POST /accounts/{account_id}/workers/workers/{worker_id}/versions", need: "Successor of the version upload, which Cloudflare marks as legacy", reason: WRITE },
  { request: "GET /accounts/{account_id}/workers/scripts/{script_name}/subdomain", need: "Whether a Worker has a public preview address", reason: `Not reviewed. The schema accepts \`Workers Metadata Read-Only\` and marks the endpoint as legacy. ${PREPARED}` },
  { request: "GET /accounts/{account_id}/r2/buckets/{bucket_name}/domains/managed", need: "Whether a bucket has a public address", reason: `${NO_GROUP} ${PREPARED}` },
  { request: "GET /accounts/{account_id}/r2/buckets/{bucket_name}/domains/custom", need: "Custom domains of a bucket. `/custom_domains` is deprecated", reason: `${NO_GROUP} ${PREPARED}` },
  { request: "GET /accounts/{account_id}/r2/buckets/{bucket_name}/cors", need: "Which sites may read a bucket from a browser", reason: `The published schema names no permission for it. ${PREPARED}` },
  { request: "Durable Object `migrations` or `exports` in an upload", need: "Create, rename or delete a Durable Object class", reason: "A version upload cannot carry it, and no earlier version can be restored across it." },
];
