/** Synthetic Cloudflare for Session C. In memory, one page per call, with faults. All data is invented. */
import { operation, type OperationId } from "../../inventory/operations.ts";
import type { Clock, PageInfo, PolicyPort, PolicyRequest, ProviderFailureCode, ProviderPort, ProviderRequest, ProviderResponse } from "../../inventory/ports.ts";
import { runScan, type Adapter, type ScanLimits } from "../../inventory/scan.ts";
import type { Scope } from "../../inventory/scope.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import type { ResourceKind, ResourceNode } from "../../inventory/types.ts";
import { computeAdapter, type ComputeReadOptions } from "../../compute/read/index.ts";
import { edgeAdapter } from "../../edge/read/index.ts";
import { storageAdapter, type StorageReadOptions } from "../../storage/read/index.ts";
import { workersAdapter, type WorkerReadOptions } from "../../workers/read/index.ts";

export type Json = Record<string, unknown>;
export const EPOCH = Date.parse("2026-01-01T00:00:00Z");
/** Any trace of this in an output is a leak. */
export const CANARY = "CANARY-do-not-show";

/** Collections by operation. Child collections use `operation:parent`. */
export class FakeCloud implements ProviderPort {
  readonly calls: ProviderRequest[] = [];
  readonly #counts = new Map<OperationId, number>();
  readonly #lists = new Map<string, Json[]>();
  readonly #items = new Map<string, unknown>();
  /** Return a response to replace the real one, or undefined to pass. */
  fault: (request: ProviderRequest, count: number) => ProviderResponse | "throw" | undefined = () => undefined;
  pageSize = 100;

  /** `owner` is an account or zone id. */
  list(id: OperationId, owner: string, items: Json[], parent = ""): this {
    this.#lists.set(`${id}|${owner}|${parent}`, items);
    return this;
  }

  rows(id: OperationId, owner: string, parent = ""): Json[] {
    const key = `${id}|${owner}|${parent}`;
    const found = this.#lists.get(key);
    if (found !== undefined) return found;
    const created: Json[] = [];
    this.#lists.set(key, created);
    return created;
  }

  item(id: OperationId, owner: string, value: unknown, key = ""): this {
    this.#items.set(`${id}|${owner}|${key}`, value);
    return this;
  }

  async read(request: ProviderRequest): Promise<ProviderResponse> {
    this.calls.push(request);
    const { operation: id, path, query } = request;
    const count = (this.#counts.get(id) ?? 0) + 1;
    this.#counts.set(id, count);
    const replaced = this.fault(request, count);
    if (replaced === "throw") throw new Error(`socket failed with ${CANARY}`);
    if (replaced !== undefined) return replaced;
    const owner = path["zone_id"] ?? path["account_id"] ?? "";
    const child = Object.entries(path).filter(([name]) => name !== "zone_id" && name !== "account_id").map(([, value]) => value).join("/");
    const prefix = typeof query["prefix"] === "string" ? query["prefix"] : "";
    if (LISTS.has(id)) {
      const all = (this.#lists.get(`${id}|${owner}|${child}`) ?? []).filter((item) => prefix === "" || String(item["key"]).startsWith(prefix));
      return this.#page(id, all, query);
    }
    const value = this.#items.get(`${id}|${owner}|${child}`);
    return value === undefined ? fail("not_found") : ok(value);
  }

  #page(id: OperationId, all: readonly Json[], query: ProviderRequest["query"]): ProviderResponse {
    const { paging } = operation(id);
    const wrap = WRAPS[id];
    const done = (items: readonly Json[], info: PageInfo = {}): ProviderResponse => ok(wrap === undefined ? items : { [wrap]: items }, info);
    if (paging === "none") return done(all);
    const size = Math.min(this.pageSize, Number(query["per_page"] ?? query["limit"] ?? 100));
    if (paging === "page") {
      const page = Number(query["page"] ?? 1);
      return done(all.slice((page - 1) * size, page * size), { page, perPage: size, totalCount: all.length });
    }
    const start = Number(query["cursor"] ?? query["page_token"] ?? 0);
    return done(all.slice(start, start + size), { cursor: start + size < all.length ? String(start + size) : null });
  }
}

const LISTS = new Set<OperationId>([
  "registrar.list", "workers.list", "workers.settings", "workers.versions", "workers.deployments", "workers.domains", "workers.routes", "builds.list",
  "pages.projects", "pages.deployments", "d1.list", "r2.list", "r2.objects", "kv.list", "kv.keys", "queues.list", "queues.consumers", "durable_objects.list",
  "vectorize.list", "ai.models", "ai_gateway.list", "workflows.list", "containers.list", "dns.list", "rulesets.zone_list", "rulesets.account_list",
  "access.apps", "access.policies", "gateway.rules", "api_shield.operations", "r2.custom_domains",
]);
const WRAPS: Partial<Record<OperationId, string>> = { "workers.settings": "bindings", "workers.versions": "items", "workers.deployments": "deployments", "r2.list": "buckets", "r2.custom_domains": "domains" };

export function ok(result: unknown, info: PageInfo = {}): ProviderResponse {
  return { ok: true, result, info, bytes: Buffer.byteLength(JSON.stringify(result) ?? "") };
}
export function fail(code: ProviderFailureCode): ProviderResponse {
  return { ok: false, code };
}

export const allowAll: PolicyPort = { authorize: () => ({ allow: true }) };
export function denyWhen(test: (request: PolicyRequest) => boolean): PolicyPort {
  return { authorize: (request) => ({ allow: !test(request) }) };
}
export function fixedClock(at = EPOCH): Clock & { at: number } {
  return { at, now() { return this.at; } };
}

export const ACCOUNT_A = "a".repeat(32);
export const ACCOUNT_B = "b".repeat(32);
export const ZONE_A = "c".repeat(32);
export const COMMIT = "1".repeat(40);
const id = (text: string): string => Buffer.from(text).toString("hex").padEnd(32, "0").slice(0, 32);
export { id as fakeId };

export function scopeA(extra: Partial<Scope> = {}): Scope {
  return {
    project: "demo-gefi", profile: "reader", policyRevision: "policy-1", revoked: false,
    accounts: [{ alias: "acct-a", id: ACCOUNT_A, env: "dev", isolation: "dedicated", zones: [{ alias: "zone-a", id: ZONE_A }] }],
    ...extra,
  };
}
export const scopeB: Scope = {
  project: "other-demo", profile: "reader", policyRevision: "policy-1", revoked: false,
  accounts: [{ alias: "acct-b", id: ACCOUNT_B, env: "dev", isolation: "dedicated", zones: [] }],
};

/** The shared fixture of #48, plus one resource of every family so each adapter has something to read. */
export function demoCloud(): FakeCloud {
  const cloud = new FakeCloud();
  const a = ACCOUNT_A;
  const at = "2026-01-01T00:00:00Z";
  cloud
    .item("accounts.get", a, { id: a, name: `Private Person ${CANARY}`, type: "standard", settings: { enforce_twofactor: true } })
    .item("zones.get", ZONE_A, { id: ZONE_A, name: "demo.example", status: "active", type: "full", paused: false, account: { id: a, name: CANARY } });
  for (const [setting, value] of [["ssl", "strict"], ["min_tls_version", "1.2"], ["tls_1_3", "on"], ["always_use_https", "on"], ["automatic_https_rewrites", "on"], ["opportunistic_encryption", "on"]] as const) {
    cloud.item("zone_settings.get", ZONE_A, { id: setting, value }, setting);
  }
  cloud.item("zone_settings.get", ZONE_A, { id: "security_header", value: { strict_transport_security: { enabled: true, max_age: 31536000, include_subdomains: true, preload: false, nosniff: true } } }, "security_header");
  cloud
    .list("workers.list", a, [{ id: "worker-a", tag: id("tag-a"), compatibility_date: "2025-12-01", handlers: ["fetch", "queue"], modified_on: at }])
    .list("workers.settings", a, [
      { type: "queue", name: "QUEUE", queue_name: "queue-a" },
      { type: "d1", name: "DB", database_id: "d1-a" },
      { type: "r2_bucket", name: "FILES", bucket_name: "bucket-a" },
      { type: "kv_namespace", name: "CACHE", namespace_id: id("kv-a") },
      { type: "durable_object_namespace", name: "ROOM", namespace_id: id("do-a"), class_name: "Room" },
      { type: "vectorize", name: "INDEX", index_name: "index-a" },
      { type: "workflow", name: "FLOW", workflow_name: "flow-a", class_name: "Flow" },
      { type: "ai", name: "AI" },
      { type: "secret_text", name: "API_KEY", text: CANARY },
      { type: "plain_text", name: "MODE", text: CANARY },
    ], "worker-a")
    .list("workers.versions", a, [{ id: "ver-2", number: 2, metadata: { source: "wrangler", created_on: at }, annotations: { "workers/commit_hash": COMMIT, "workers/message": CANARY } }, { id: "ver-1", number: 1, metadata: { created_on: at } }], "worker-a")
    .list("workers.deployments", a, [
      { id: "dep-2", source: "api", strategy: "percentage", created_on: "2026-01-01T00:00:00Z", author_email: `${CANARY}@demo.example`, versions: [{ version_id: "ver-2", percentage: 90 }, { version_id: "ver-1", percentage: 10 }] },
      { id: "dep-1", source: "api", strategy: "percentage", created_on: "2025-12-01T00:00:00Z", versions: [{ version_id: "ver-1", percentage: 100 }] },
    ], "worker-a")
    .list("builds.list", a, [{ build_uuid: "build-2", status: "stopped", build_outcome: "success", created_on: at, build_trigger_metadata: { commit_hash: COMMIT, branch: "main", author: CANARY } }], id("tag-a"))
    .list("workers.routes", ZONE_A, [{ id: "route-1", pattern: "api.demo.example/*", script: "worker-a" }])
    .list("workers.domains", a, [{ id: "dom-1", hostname: "app.demo.example", zone_id: ZONE_A, service: "worker-a", enabled: true }])
    .list("pages.projects", a, [{ name: "site-a", production_branch: "main", subdomain: "site-a.pages.dev", domains: ["www.demo.example"], build_config: { root_dir: "web", destination_dir: "dist" }, source: { type: "github", config: { owner: CANARY } }, canonical_deployment: { id: "pd-1" } }])
    .list("pages.deployments", a, [
      { id: "pd-1", environment: "production", latest_stage: { name: "deploy", status: "success" }, deployment_trigger: { metadata: { branch: "main", commit_hash: COMMIT, commit_message: CANARY } }, created_on: at },
      { id: "pd-2", environment: "preview", latest_stage: { name: "build", status: "failure" }, deployment_trigger: { metadata: { branch: "feature", commit_hash: "2".repeat(40) } }, created_on: at },
    ], "site-a")
    .list("d1.list", a, [{ uuid: "d1-a", name: "db-a", version: "production", num_tables: 3, file_size: 4096, jurisdiction: "eu" }])
    .item("d1.schema", a, [{ success: true, results: [{ type: "table", name: "users", tbl_name: "users", sql: `CREATE TABLE users (id TEXT DEFAULT '${CANARY}')` }] }], "d1-a")
    .list("r2.list", a, [{ name: "bucket-a", location: "WEUR", storage_class: "Standard", jurisdiction: "default" }])
    .list("r2.objects", a, [{ key: "reports/one.csv", size: 10 }, { key: "reports/two.csv", size: 20 }, { key: `private/${CANARY}`, size: 30 }], "bucket-a")
    .list("kv.list", a, [{ id: id("kv-a"), title: "cache-a", supports_url_encoding: true }])
    .list("kv.keys", a, [{ name: `session:${CANARY}` }, { name: "session:2" }, { name: `${CANARY}/x` }], id("kv-a"))
    .list("queues.list", a, [
      { queue_id: id("q-a"), queue_name: "queue-a", settings: { delivery_delay: 0, message_retention_period: 345600 }, producers_total_count: 1, consumers_total_count: 1 },
      { queue_id: id("q-dlq"), queue_name: "queue-a-dlq", settings: {} },
    ])
    .list("queues.consumers", a, [{ consumer_id: "con-1", type: "worker", script_name: "worker-a", dead_letter_queue: "queue-a-dlq", settings: { batch_size: 10, max_retries: 3 } }], id("q-a"))
    .list("durable_objects.list", a, [{ id: id("do-a"), name: "worker-a_Room", class: "Room", script: "worker-a", use_sqlite: true }])
    .list("vectorize.list", a, [{ name: "index-a", config: { dimensions: 768, metric: "cosine" }, description: CANARY }])
    .list("ai.models", a, [{ id: "m1", name: "@cf/demo/model", task: { name: "Text Generation" } }])
    .list("ai_gateway.list", a, [{ id: "gw-a", collect_logs: true, authentication: true, cache_ttl: 0 }])
    .list("workflows.list", a, [{ id: "wf-1", name: "flow-a", class_name: "Flow", script_name: "worker-a", instances: { running: 1, complete: 4 } }])
    .list("containers.list", a, [{ id: "ct-1", name: "runner-a", image: `registry.cloudflare.com/${a}/runner@sha256:${"d".repeat(64)}`, max_instances: 2, instances: 1, durable_objects: { namespace_id: id("do-a") }, constraints: { regions: ["WEUR"] } }])
    .list("dns.list", ZONE_A, [
      { id: "rec-1", type: "CNAME", name: "www.demo.example", content: "site-a.pages.dev", proxied: true, ttl: 1 },
      { id: "rec-2", type: "TXT", name: "demo.example", content: `site-verification=${CANARY}`, proxied: false, ttl: 300, comment: CANARY },
      { id: "rec-3", type: "NS", name: "lab.demo.example", content: "ns1.elsewhere.example", proxied: false, ttl: 300 },
      { id: "rec-5", type: "AAAA", name: "api.demo.example", content: "100::", proxied: true, ttl: 1 },
      { id: "rec-4", type: "A", name: "origin.demo.example", content: "10.1.2.3", proxied: false, ttl: 300 },
    ])
    .list("registrar.list", a, [{ domain_name: "demo.example", status: "active", auto_renew: true, locked: true, registrant_contact: { email: CANARY } }])
    .list("rulesets.zone_list", ZONE_A, [{ id: "rs-zone", kind: "zone", phase: "http_request_firewall_custom", version: "3", name: CANARY }])
    .item("rulesets.zone_get", ZONE_A, { id: "rs-zone", version: "3", rules: [{ id: "r1", action: "block", enabled: true, version: "1", expression: `ip.src eq 203.0.113.9 and http.cookie contains "${CANARY}"` }, { id: "r2", action: "skip", enabled: false, version: "1", expression: "true" }] }, "rs-zone")
    .list("rulesets.account_list", a, [{ id: "rs-root", kind: "root", phase: "http_request_firewall_custom", version: "1" }, { id: "rs-custom", kind: "custom", phase: "http_request_firewall_custom", version: "5" }])
    .item("rulesets.account_get", a, { id: "rs-root", version: "1", rules: [{ id: "x1", action: "execute", enabled: true, version: "1", expression: "true", action_parameters: { id: "rs-custom" } }] }, "rs-root")
    .item("rulesets.account_get", a, { id: "rs-custom", version: "5", rules: [{ id: "c1", action: "log", enabled: true, version: "1", expression: "true" }] }, "rs-custom")
    .list("access.policies", a, [{ id: "ap-1", name: `Policy for ${CANARY}`, decision: "allow", include: [{ email: { email: `${CANARY}@demo.example` } }], require: [{ geo: { country_code: "DE" } }], session_duration: "24h" }])
    .list("access.apps", a, [{ id: "app-1", name: CANARY, type: "self_hosted", domain: "app.demo.example", policies: [{ id: "ap-1", precedence: 1 }] }])
    .list("gateway.rules", a, [{ id: "gwr-1", name: CANARY, action: "block", enabled: true, precedence: 10, traffic: `http.request.host == "${CANARY}"` }])
    .item("api_shield.config", ZONE_A, { auth_id_characteristics: [{ type: "header", name: `x-${CANARY}` }] })
    .list("api_shield.operations", ZONE_A, [{ operation_id: "op-1", method: "GET", host: "api.demo.example", endpoint: `/users/{var1}/${CANARY}` }]);
  // The second project uses the same Worker label under another account.
  cloud
    .item("accounts.get", ACCOUNT_B, { id: ACCOUNT_B, type: "standard" })
    .list("workers.list", ACCOUNT_B, [{ id: "worker-a", tag: id("tag-b") }, { id: "foreign-only", tag: id("tag-c") }]);
  return cloud;
}

/** Everything the host has to approve, so that the gated reads run too. */
export const fullApprovals = {
  confirmedOperations: ["registrar.list", "containers.list", "r2.get"],
  d1Schema: ["d1-a"], r2Prefixes: { "bucket-a": ["reports/"] }, kvKeys: [id("kv-a")], kvGroups: ["session"], workerSource: ["worker-a"],
} as const;

export interface ScanSetup {
  readonly cloud?: FakeCloud;
  readonly scope?: Scope;
  readonly policy?: PolicyPort;
  readonly clock?: Clock;
  readonly limits?: Partial<ScanLimits>;
  readonly workers?: WorkerReadOptions;
  readonly storage?: StorageReadOptions;
  readonly compute?: ComputeReadOptions;
  readonly artifacts?: Map<string, Uint8Array>;
  readonly adapters?: readonly Adapter[];
  readonly hsts?: boolean;
}

export const adaptersWith = (setup: ScanSetup = {}, artifacts = setup.artifacts): readonly Adapter[] => [workersAdapter(setup.workers),
    storageAdapter(setup.storage),
    computeAdapter(setup.compute),
    edgeAdapter({ contentKey: Buffer.alloc(32, 7), hsts: setup.hsts ?? true, ...(artifacts === undefined ? {} : { artifacts: { put: (digest, bytes) => void artifacts.set(digest, bytes) } }) })];
export async function scan(setup: ScanSetup = {}): Promise<{ snapshot: Snapshot; stats: { calls: number; bytes: number; pages: number }; withheld: number }> {
  const { cloud = demoCloud(), scope = scopeA(), policy = allowAll, clock = fixedClock(), limits = {} } = setup;
  const result = await runScan({ scope, provider: cloud, policy, clock, integration: "mock", limits }, setup.adapters ?? adaptersWith(setup));
  return { snapshot: result.snapshot, stats: result.stats, withheld: result.operatorNotes.withheld };
}

export function find(snapshot: Pick<Snapshot, "nodes">, kind: ResourceKind, label?: string): ResourceNode {
  const found = snapshot.nodes.filter((node) => node.kind === kind && (label === undefined || node.label === label));
  if (found.length !== 1) throw new Error(`expected one ${kind} ${label ?? ""}, found ${found.length}`);
  return found[0] as ResourceNode;
}

/** `kind:label -edge-> kind:label`, for exact comparison of a whole graph. */
export function drawing(snapshot: Snapshot): string[] {
  const names = new Map(snapshot.nodes.map((node) => [node.ref, `${node.kind}:${node.label}`]));
  return snapshot.edges.map((edge) => `${names.get(edge.from)} -${edge.kind}-> ${names.get(edge.to)}`).sort();
}

/** Small seeded generator (mulberry32), so every random case can be repeated. */
export function seeded(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let value = Math.imul(state ^ (state >>> 15), 1 | state);
    value = (value + Math.imul(value ^ (value >>> 7), 61 | value)) ^ value;
    return ((value ^ (value >>> 14)) >>> 0) / 4294967296;
  };
}

export function shuffled<T>(items: readonly T[], random: () => number): T[] {
  const copy = [...items];
  for (let index = copy.length - 1; index > 0; index -= 1) {
    const other = Math.floor(random() * (index + 1));
    [copy[index], copy[other]] = [copy[other] as T, copy[index] as T];
  }
  return copy;
}
