// Every change this connector can describe. A pair that is not here does not exist, whatever a request says.
import { bool, closed, integer, list, literal, name, orNull, ref, Refusal, sha, text } from "./core.ts";
import type { Check, Json, JsonObject } from "./core.ts";

export type Environment = "dev" | "staging" | "prod";
/** D: scoped development grant. H: independent human approval. X: separate destructive authority. */
export type Capability = "D" | "H" | "X";
export type Risk = "low" | "medium" | "high" | "critical";
export type Recovery =
  | "restore_before_image" // Put the recorded earlier state back.
  | "previous_version" // Send traffic to a version that was read back earlier. Data stays as it is.
  | "forward_fix" // Cannot be undone in place. Correct it with a further reviewed change.
  | "leave_in_place" // A new, unused resource. It stays until a person decides.
  | "rotate_again" // The earlier value cannot be read back.
  | "restore_from_backup"; // Only a tested restore brings the data back.

export interface Entry {
  readonly kind: string;
  readonly action: string;
  /** Row of the provider register in issue 60. Session A owns that register. */
  readonly operation: string;
  /** `unconfirmed`: the register has no confirmed permission for it, so it stays refused. */
  readonly status: "supported" | "unconfirmed";
  readonly group: "release" | "settings" | "exposure" | "policy" | "secret" | "storage" | "migration" | "removal";
  readonly recovery: Recovery;
  readonly desired: Check;
}

const seconds = integer(0, 86_400);
const hostname = text(/^(?:\*\.)?(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$/);
const percent = integer(1, 100);
const region = literal("eu", "us", "auto");
const nothing = literal(null);

const binding = closed({
  name: text(/^[A-Za-z_][A-Za-z0-9_]{0,63}$/),
  type: literal("d1_database", "r2_bucket", "kv_namespace", "queue", "service", "vectorize", "durable_object"),
  target: text(/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$/),
});

const deployFields = {
  worker: name,
  bundleDigest: sha,
  configDigest: sha,
  bindings: list(binding, 64),
  /** Digest of the ordered Durable Object lifecycle steps. A change in it cannot be uploaded or rolled back. */
  lifecycleDigest: orNull(sha),
  databases: list(closed({ ref, position: integer(0, 9999), journalDigest: sha }), 8),
  traffic: list(percent, 6, 1),
};
const legacyDeploy = closed(deployFields);
const sourcedDeploy = closed({ ...deployFields, sourceSha: text(/^[0-9a-f]{40}$/) });
const deploy: Check = (value, path) => {
  const shape = value !== null && typeof value === "object" && Object.hasOwn(value, "sourceSha") ? sourcedDeploy : legacyDeploy;
  shape(value, path);
};

const queue = closed({ name, retentionSeconds: integer(60, 1_209_600), deliveryDelaySeconds: seconds });
const dns = closed({
  type: literal("A", "AAAA", "CNAME", "TXT", "MX", "CAA"),
  name: hostname,
  content: text(/^[\x20-\x7e]+$/, 2048),
  ttl: (value, path) => (value === 1 ? undefined : integer(60, 86_400)(value, path)),
  proxied: bool,
});
const rule = closed({
  id: ref,
  manager: text(/^[a-z]+:[a-z0-9-]{1,63}$/),
  action: literal("block", "challenge", "managed_challenge", "log", "skip", "execute"),
  expression: text(/^[\x20-\x7e]+$/, 4096),
  enabled: bool,
});

const entry = (
  id: string,
  operation: string,
  group: Entry["group"],
  recovery: Recovery,
  desired: Check,
  status: Entry["status"] = "supported",
): Entry => {
  const [kind = "", action = ""] = id.split(".");
  return { kind, action, operation, group, recovery, desired, status };
};
const remove = (kind: string, operation: string, recovery: Recovery): Entry => entry(`${kind}.retire`, operation, "removal", recovery, nothing);

export const CATALOGUE: readonly Entry[] = [
  entry("worker.deploy", "POST A/workers/scripts/{script_name}/versions", "release", "previous_version", deploy),
  entry("worker.rollback", "POST A/workers/scripts/{script_name}/deployments", "release", "previous_version", closed({ worker: name, version: ref })),
  entry("worker.configure", "PATCH A/workers/scripts/{script_name}/settings", "settings", "restore_before_image", closed({ observability: bool, logpush: bool })),
  entry("worker_secret.rotateSecret", "PUT A/workers/scripts/{script_name}/secrets", "secret", "rotate_again",
    closed({ worker: ref, name: text(/^[A-Z][A-Z0-9_]{0,63}$/), vaultRef: ref, vaultVersion: integer(1, 1_000_000) })),
  entry("worker_route.create", "POST Z/workers/routes", "exposure", "leave_in_place", closed({ pattern: text(/^[a-z0-9*.-]+\/[a-z0-9*/_-]*$/), worker: name })),
  entry("worker_route.update", "PUT Z/workers/routes/{route_id}", "exposure", "restore_before_image", closed({ pattern: text(/^[a-z0-9*.-]+\/[a-z0-9*/_-]*$/), worker: name })),
  entry("worker_domain.create", "PUT A/workers/domains", "exposure", "leave_in_place", closed({ hostname, worker: name })),
  entry("d1_database.create", "POST A/d1/database", "storage", "leave_in_place", closed({ name, region, readReplication: literal("auto", "disabled") })),
  entry("d1_database.update", "PATCH A/d1/database/{database_id}", "storage", "restore_before_image", closed({ readReplication: literal("auto", "disabled") })),
  entry("d1_database.migrate", "POST A/d1/database/{database_id}/query", "migration", "restore_from_backup",
    closed({ from: integer(0, 9999), to: integer(1, 9999), journalDigest: sha, pending: list(closed({ name: text(/^\d{4}_[a-z0-9_]+\.sql$/), digest: sha }), 100, 1) })),
  // Public access is not a setting here. A bucket is created private or not at all.
  entry("r2_bucket.create", "POST A/r2/buckets", "storage", "leave_in_place", closed({ name, region, storageClass: literal("Standard", "InfrequentAccess"), publicAccess: literal(false) })),
  entry("r2_bucket.update", "PATCH A/r2/buckets/{bucket_name}", "storage", "restore_before_image", closed({ storageClass: literal("Standard", "InfrequentAccess") }), "unconfirmed"),
  entry("kv_namespace.create", "POST A/storage/kv/namespaces", "storage", "leave_in_place", closed({ name })),
  entry("kv_namespace.update", "PUT A/storage/kv/namespaces/{namespace_id}", "storage", "restore_before_image", closed({ name })),
  entry("queue.create", "POST A/queues", "storage", "leave_in_place", queue),
  entry("queue.update", "PATCH A/queues/{queue_id}", "storage", "restore_before_image", queue),
  entry("queue_consumer.create", "POST A/queues/{queue_id}/consumers", "storage", "leave_in_place",
    closed({ queue: ref, worker: ref, deadLetterQueue: orNull(ref), maxRetries: integer(0, 100), maxBatchSize: integer(1, 100) })),
  entry("dns_record.create", "POST Z/dns_records", "exposure", "leave_in_place", dns),
  entry("dns_record.update", "PATCH Z/dns_records/{dns_record_id}", "exposure", "restore_before_image", dns),
  entry("zone_setting.update", "PATCH Z/settings/{setting_id}", "policy", "restore_before_image",
    closed({ setting: literal("ssl", "min_tls_version", "always_use_https", "tls_1_3"), value: literal("off", "on", "flexible", "full", "strict", "1.0", "1.1", "1.2", "1.3") })),
  entry("ruleset.update", "PUT Z/rulesets/{ruleset_id}", "policy", "restore_before_image",
    closed({ phase: literal("http_request_firewall_custom", "http_request_firewall_managed", "http_ratelimit"), version: integer(1, 1_000_000), rules: list(rule, 200) })),
  entry("access_app.update", "PUT A/access/apps/{app_id}", "policy", "restore_before_image", closed({ name, hostname, policies: list(ref, 50) })),
  entry("access_policy.update", "PUT A/access/policies/{policy_id}", "policy", "restore_before_image",
    closed({ name, decision: literal("allow", "deny", "non_identity"), include: list(ref, 100), operators: list(ref, 100) })),
  remove("dns_record", "DELETE Z/dns_records/{dns_record_id}", "restore_before_image"),
  remove("worker_route", "DELETE Z/workers/routes/{route_id}", "restore_before_image"),
  remove("worker", "DELETE A/workers/scripts/{script_name}", "forward_fix"),
  remove("d1_database", "DELETE A/d1/database/{database_id}", "restore_from_backup"),
  remove("r2_bucket", "DELETE A/r2/buckets/{bucket_name}", "restore_from_backup"),
  remove("kv_namespace", "DELETE A/storage/kv/namespaces/{namespace_id}", "restore_from_backup"),
  remove("queue", "DELETE A/queues/{queue_id}", "restore_from_backup"),
];

export function lookup(kind: string, action: string): Entry {
  const found = CATALOGUE.find((item) => item.kind === kind && item.action === action);
  if (found === undefined) throw new Refusal("unsupported_action", "this kind and action are not in the catalogue");
  if (found.status !== "supported") throw new Refusal("operation_unconfirmed", `${kind}.${action} has no confirmed provider permission`);
  return found;
}

export function capabilityFor(item: Entry, environment: Environment): Capability {
  if (item.group === "removal") return "X";
  const always = ["exposure", "policy", "secret", "migration"].includes(item.group) || item.action === "rollback";
  return always || environment !== "dev" ? "H" : "D";
}

const LEVELS: readonly Risk[] = ["low", "medium", "high", "critical"];
export const highest = (risks: readonly Risk[]): Risk => LEVELS[Math.max(0, ...risks.map((risk) => LEVELS.indexOf(risk)))]!;

const TLS_STRENGTH: Readonly<Record<string, readonly string[]>> = {
  ssl: ["off", "flexible", "full", "strict"],
  min_tls_version: ["1.0", "1.1", "1.2", "1.3"],
  always_use_https: ["off", "on"],
  tls_1_3: ["off", "on"],
};

/** Risk with its reasons. It can only rise with the environment. It never lowers the needed approval. */
export function classify(item: Entry, environment: Environment, before: Json, after: Json): { risk: Risk; reasons: string[] } {
  const base: Record<Entry["group"], Risk> = {
    release: "medium", settings: "low", exposure: "high", policy: "high", secret: "high", storage: "low", migration: "high", removal: "critical",
  };
  const found: { risk: Risk; reason: string }[] = [{ risk: base[item.group], reason: `${item.group}_change` }];
  if (environment === "prod") found.push({ risk: "high", reason: "production" });
  const old = before as JsonObject | null;
  const next = after as JsonObject | null;
  if (item.kind === "zone_setting" && old !== null && next !== null) {
    const order = TLS_STRENGTH[String(next["setting"])] ?? [];
    if (!order.includes(String(next["value"]))) throw new Refusal("invalid", "this value does not belong to this zone setting");
    if (order.indexOf(String(next["value"])) < order.indexOf(String(old["value"]))) found.push({ risk: "critical", reason: "weakens_transport_security" });
  }
  if (item.kind === "worker" && item.action === "deploy" && old !== null && !samePart(old, next, "lifecycleDigest")) {
    found.push({ risk: "high", reason: "durable_object_lifecycle" });
  }
  if (item.kind === "dns_record" && old?.["proxied"] === true && next?.["proxied"] === false) found.push({ risk: "critical", reason: "exposes_origin" });
  if (item.kind === "ruleset" && old !== null && next !== null && weaker(old["rules"] as readonly JsonObject[], next["rules"] as readonly JsonObject[])) found.push({ risk: "critical", reason: "weakens_firewall" });
  if (item.kind === "access_policy" && old !== null && next !== null) {
    const known = old["include"] as readonly string[];
    if ((next["include"] as readonly string[]).some((group) => !known.includes(group))) found.push({ risk: "critical", reason: "widens_access" });
    // A group that a deny policy no longer names is let in by whatever policy comes after it.
    if (old["decision"] === "deny" && (next["decision"] !== "deny" || known.some((group) => !(next["include"] as readonly string[]).includes(group)))) found.push({ risk: "critical", reason: "widens_access" });
  }
  // Older messages are deleted at once, and putting the setting back does not return them.
  if (item.kind === "queue" && old !== null && next !== null && Number(next["retentionSeconds"]) < Number(old["retentionSeconds"])) found.push({ risk: "critical", reason: "deletes_messages" });
  return { risk: highest(found.map((line) => line.risk)), reasons: found.map((line) => line.reason) };
}

/** `execute` runs a managed ruleset, and what that stops is lost with the rule that runs it. */
const STOPS = ["block", "challenge", "managed_challenge", "execute"];
/**
 * True when a rule that stops requests is gone, off, softer or about other requests, when a new rule skips others, or
 * when a known one that skips now comes before a stopping rule that used to come first.
 */
function weaker(old: readonly JsonObject[], next: readonly JsonObject[]): boolean {
  const lost = old.some((rule) => {
    if (rule["enabled"] !== true || !STOPS.includes(String(rule["action"]))) return false;
    const now = next.find((item) => item["id"] === rule["id"]);
    return now === undefined || now["enabled"] !== true || now["expression"] !== rule["expression"] || (now["action"] !== rule["action"] && now["action"] !== "block");
  });
  const skips = (rules: readonly JsonObject[]): string[] => rules.filter((rule) => rule["enabled"] === true && rule["action"] === "skip").map((rule) => `${String(rule["id"])} ${String(rule["expression"])}`);
  /** Each stopping rule that a skipping rule comes before, as "skip stop". */
  const spared = (rules: readonly JsonObject[]): string[] => rules.flatMap((rule, i) => (rule["enabled"] !== true || rule["action"] !== "skip" ? [] :
    rules.slice(i + 1).filter((item) => item["enabled"] === true && STOPS.includes(String(item["action"]))).map((item) => `${String(rule["id"])} ${String(item["id"])}`)));
  const stopped = new Set(old.filter((rule) => rule["enabled"] === true && STOPS.includes(String(rule["action"]))).map((rule) => String(rule["id"])));
  const before = spared(old);
  return lost || skips(next).some((rule) => !skips(old).includes(rule)) || spared(next).some((pair) => !before.includes(pair) && stopped.has(pair.split(" ")[1]!));
}

function samePart(a: JsonObject, b: JsonObject | null, key: string): boolean {
  return (a[key] ?? null) === (b?.[key] ?? null);
}
