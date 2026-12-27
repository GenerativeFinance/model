/**
 * The state of a resource and the bodies of its changes, in terms that a person can approve before a version exists.
 *
 * A provider identifier never appears here. A Worker version is a handle, or `$step:n` for the version that step n of
 * the plan uploads. The rule for the serving state and for handles is Session D's (`release/connector.ts`).
 */
import type { Kind } from "./operations.ts";
import { digest, type Json, sha256 } from "./canonical.ts";
import type { Step, StepPlan, Traffic } from "./documents.ts";
import { Denied } from "./reasons.ts";

export const UPLOAD = "workers.versions.create";
export const DEPLOYMENT = "workers.deployments.create";

/**
 * The registered operations that carry out each kind of change, by tool. One permission covers several operations, so
 * the permission alone would let an approved deployment delete the Worker.
 *
 * `create` is left out, because its target does not exist yet.
 */
export const CHANGES: Readonly<Partial<Record<string, Readonly<Record<string, readonly string[]>>>>> = {
  cf_deploy: { "deploy:worker": [UPLOAD, DEPLOYMENT] },
  cf_rollback: { "rollback:worker": [DEPLOYMENT] },
  cf_apply: {
    "update:worker": ["workers.settings.edit"], "rotate_secret:worker": ["workers.secrets.put"], "update:queue": ["queues.edit"],
    "update:kv": ["kv.namespaces.update"], "migrate:d1": ["d1.query.write"], "update:worker_route": ["workers.routes.update"],
    "update:dns_record": ["dns.records.edit"], "update:ruleset": ["zones.rulesets.update"], "update:access_app": ["access.apps.update"],
    "update:access_policy": ["access.policies.update"], "retire:dns_record": ["dns.records.delete"], "retire:worker_route": ["workers.routes.delete"],
    "retire:worker": ["workers.scripts.delete"], "retire:d1": ["d1.databases.delete"], "retire:r2": ["r2.buckets.delete"],
    "retire:kv": ["kv.namespaces.delete"], "retire:queue": ["queues.delete"],
  },
}; // prettier-ignore

/** The one read that shows the state of each kind of resource. For a Worker, releases look at what serves. */
const STATE: Readonly<Partial<Record<Kind, string>>> = {
  worker: "workers.settings.get", worker_route: "workers.routes.list", d1: "d1.databases.get", r2: "r2.buckets.list", kv: "kv.namespaces.list",
  queue: "queues.get", dns_record: "dns.records.get", ruleset: "zones.rulesets.get", access_app: "access.apps.list", access_policy: "access.policies.list",
}; // prettier-ignore
export const SERVING = "workers.deployments.list";
export const stateReadOf = (operation: string, kind: Kind): string | undefined => (operation === "deploy" || operation === "rollback" ? SERVING : STATE[kind]);

const handle = (...parts: readonly string[]): string => `ref_${digest(parts).slice(0, 40)}`;
export const versionRef = (account: string, worker: string, id: string): string => handle("version", account, worker, id);
export const jobRef = (planDigest: string): string => handle("job", planDigest);
export const servingDigest = (worker: string, active: Traffic): string =>
  digest({ worker, active: active.map(({ version, percent }) => ({ version, percent })).sort((a, b) => (a.version < b.version ? -1 : 1)) });
/** The digest that Session A's gateway computes, over the body with handles. */
export const bodyDigest = (body: Json): string => sha256(JSON.stringify(body));
export const deploymentBody = (traffic: Traffic): Json => ({ strategy: "percentage", versions: traffic.map(({ version, percent }) => ({ version_id: version, percentage: percent })) });

export type Named = (version: string) => string;
const isRecord = (value: unknown): value is { readonly [key: string]: Json } => typeof value === "object" && value !== null && !Array.isArray(value);

/** What serves now, from the provider's own answer, or null when the answer leaves it open. */
export function servingOf(result: Json, nameOf: Named): Traffic | null {
  const all = isRecord(result) ? result["deployments"] : null;
  if (!Array.isArray(all) || all.length === 0) return null;
  const times = all.map((d: Json) => (isRecord(d) && typeof d["created_on"] === "string" ? Date.parse(d["created_on"]) : NaN));
  // The list may go on. Its first page is enough only when it visibly begins with the newest entry.
  if (times.some((at) => !Number.isFinite(at)) || !times.every((at, i) => i === 0 || at < times[i - 1]!)) return null;
  const versions = (all[0] as { readonly [key: string]: Json })["versions"];
  if (!Array.isArray(versions) || versions.length === 0) return null;
  const out = versions.map((v: Json) => (isRecord(v) && typeof v["version_id"] === "string" && Number.isSafeInteger(v["percentage"]) ? { version: nameOf(v["version_id"]), percent: v["percentage"] as number } : null));
  return out.every((v) => v !== null) && new Set(out.map((v) => v!.version)).size === out.length ? (out as Traffic) : null;
}

type Field = readonly [name: string, path: readonly string[], type: "string" | "number" | "boolean"];
/**
 * The settings that each registered update covers, with Session D's names and digest (`release/families.ts`). The policy reads them
 * from the provider's own answer. A change of anything else in the same resource does not show here, and the update does
 * not touch it. For every other operation the resource is compared as a whole.
 */
const SETTINGS: Readonly<Record<string, { readonly kind: string; readonly fields: readonly Field[] }>> = {
  "workers.settings.edit": { kind: "worker", fields: [["observability", ["observability", "enabled"], "boolean"], ["logpush", ["logpush"], "boolean"]] },
  "queues.edit": { kind: "queue", fields: [["name", ["queue_name"], "string"], ["retentionSeconds", ["settings", "message_retention_period"], "number"], ["deliveryDelaySeconds", ["settings", "delivery_delay"], "number"]] },
  "kv.namespaces.update": { kind: "kv_namespace", fields: [["name", ["title"], "string"]] },
  "workers.routes.update": { kind: "worker_route", fields: [["pattern", ["pattern"], "string"], ["worker", ["script"], "string"]] },
  "dns.records.edit": { kind: "dns_record", fields: [["type", ["type"], "string"], ["name", ["name"], "string"], ["content", ["content"], "string"], ["ttl", ["ttl"], "number"], ["proxied", ["proxied"], "boolean"]] },
}; // prettier-ignore
/** Every place in a body that holds a value, as its path in JSON. */
function leaves(value: Json, path: readonly string[] = []): string[] {
  return isRecord(value) && Object.keys(value).length > 0 ? Object.entries(value).flatMap(([key, inner]) => leaves(inner, [...path, key])) : [JSON.stringify(path)];
}
/**
 * The state that a settings body leads to, or null when that cannot be said. Each request sets every covered field and
 * nothing else. So an approved body cannot overwrite something that the approved state does not show.
 */
export function stateFrom(operation: string, body: Json): string | null {
  const settings = Object.hasOwn(SETTINGS, operation) ? SETTINGS[operation] : undefined;
  const covered = new Set(settings?.fields.map(([, path]) => JSON.stringify(path)));
  return settings && leaves(body).every((path) => covered.has(path)) ? resourceDigest(operation, body) : null;
}
/**
 * Updates that the provider documents as a replacement of the whole resource (PUT). Whatever their body leaves out may
 * be lost at every level. The other ones are PATCH requests, whose top level keeps what it is not told.
 */
const REPLACES: ReadonlySet<string> = new Set(["kv.namespaces.update", "workers.routes.update"]);
/** What an answer says about a resource without being a setting of it. Anything unknown counts as a setting. */
const NOT_SETTINGS: ReadonlySet<string> = new Set(["id", "created_on", "modified_on", "etag", "supports_url_encoding"]);
const isSet = (value: Json): boolean => value !== null && !(isRecord(value) && !Object.values(value).some(isSet)) && !(Array.isArray(value) && value.length === 0);

/**
 * Settings that are there now and that an update would not mention, although it sets something beside them. The
 * documentation does not say whether they survive, so the update is ambiguous and must not be sent. An unset one
 * (`null` or empty) has nothing to lose.
 */
export function leftOut(operation: string, mine: Json): string[] {
  const settings = Object.hasOwn(SETTINGS, operation) ? SETTINGS[operation] : undefined;
  if (!settings) return [];
  const covered = settings.fields.map(([, path]) => path);
  const walk = (at: Json, path: readonly string[]): string[] =>
    !isRecord(at) ? [] : Object.entries(at).flatMap(([key, value]) => {
      const here = [...path, key];
      const inside = covered.filter((c) => here.every((k, i) => c[i] === k));
      if (inside.some((c) => c.length === here.length)) return [];
      if (inside.length > 0) return walk(value, here);
      const exposed = path.length > 0 || (REPLACES.has(operation) && !NOT_SETTINGS.has(key));
      return exposed && isSet(value) ? [here.join(".")] : [];
    });
  return walk(mine, []).sort();
}

const ordered = (value: Json): Json =>
  Array.isArray(value) ? value.map((v: Json) => ordered(v)) : isRecord(value) ? Object.fromEntries(Object.keys(value).sort().map((k) => [k, ordered(value[k]!)])) : value;
/** Digest of everything set that an update of settings does not cover, to see afterwards that it touched nothing else. */
export function besideOf(operation: string, mine: Json): string | null {
  const settings = Object.hasOwn(SETTINGS, operation) ? SETTINGS[operation] : undefined;
  if (!settings || !isRecord(mine)) return null;
  const covered = new Set(settings.fields.map(([, path]) => JSON.stringify(path)));
  const strip = (at: { readonly [key: string]: Json }, path: readonly string[]): Json =>
    Object.fromEntries(Object.entries(at).flatMap(([key, value]) => {
      const here = [...path, key];
      if (covered.has(JSON.stringify(here)) || (path.length === 0 && NOT_SETTINGS.has(key)) || !isSet(value)) return [];
      return [[key, isRecord(value) ? strip(value, here) : value]];
    }));
  return sha256(JSON.stringify(ordered(strip(mine, []))));
}
/** Whether a step is done only when its state was read back. For any other one, the provider's own yes must do. */
export const readBack = (operation: string): boolean => operation === DEPLOYMENT || Object.hasOwn(SETTINGS, operation);
export const settingDigest = (kind: string, state: Json): string => digest({ kind, state });

/** The state of one resource as the registered operation that will change it sees it. */
export function resourceDigest(operation: string, mine: Json): string | null {
  const settings = Object.hasOwn(SETTINGS, operation) ? SETTINGS[operation] : undefined;
  if (mine === null) return null;
  if (!settings) {
    try {
      return digest(mine);
    } catch {
      return null; // Something that has no canonical form, such as a fraction. It counts as not seen.
    }
  }
  const state: Record<string, Json> = {};
  for (const [name, path, type] of settings.fields) {
    const found = path.reduce<Json | undefined>((at, key) => (isRecord(at) && Object.hasOwn(at, key) ? at[key] : undefined), mine);
    if (typeof found !== type || found === "" || (type === "number" && !Number.isSafeInteger(found))) return null; // A missing setting is never taken for its default.
    state[name] = found as Json;
  }
  return settingDigest(settings.kind, state);
}
/** One resource in an answer. In a list, it is the entry with the resource's own identifier. */
export function entryOf(result: Json, id: string): Json {
  const items = Array.isArray(result) ? result : isRecord(result) ? Object.values(result).find((v) => Array.isArray(v) && ["buckets", "items"].some((k) => result[k] === v)) : undefined;
  if (!Array.isArray(items)) return result;
  const mine = items.filter((item: Json) => isRecord(item) && [item["id"], item["name"], item["uid"]].includes(id));
  return mine.length === 1 ? (mine[0] as Json) : null;
}

/** The only queries that a schema read may send. The endpoint would run any other statement as well. */
export const SCHEMA_QUERIES: ReadonlySet<string> = new Set(["SELECT name, type FROM sqlite_master ORDER BY name"].map((sql) => JSON.stringify({ sql })));

/** A body as it leaves, with every digest that an approval may name for it. `value` is what it says, without files. */
export interface Outgoing {
  readonly digests: readonly string[];
  readonly value: Json;
}
/**
 * The body of a request, from its bytes. The handler could still change the object that Session A made them from, so
 * a digest of that object proves nothing. The two form uploads are taken apart, put together again and compared.
 */
export function outgoingOf(raw: Uint8Array | null, type: string | undefined): Outgoing | null {
  if (raw === null) return { digests: [], value: null };
  try {
    if (type === "application/json") {
      const text = new TextDecoder("utf-8", { fatal: true }).decode(raw);
      return { digests: [sha256(text)], value: JSON.parse(text) as Json };
    }
    const boundary = /^multipart\/form-data; boundary=(gefi-[0-9a-f]{40})$/.exec(type ?? "")?.[1];
    if (!boundary) return null;
    // Latin-1 keeps every byte as one character.
    const text = Buffer.from(raw).toString("latin1");
    const [start, end] = [`--${boundary}\r\n`, `\r\n--${boundary}--\r\n`];
    if (!text.startsWith(start) || !text.endsWith(end) || text.split(boundary).length !== text.split(`\r\n--${boundary}`).length + 1) return null;
    const [config, ...files] = text.slice(start.length, -end.length).split(`\r\n--${boundary}\r\n`);
    const head = /^content-disposition: form-data; name="(metadata|settings)"\r\ncontent-type: application\/json\r\n\r\n/.exec(config!);
    if (!head) return null;
    const told = Buffer.from(config!.slice(head[0].length), "latin1").toString("utf8");
    const value = JSON.parse(told) as Json;
    const modules = files.map((file) => {
      const [all, name, again, kind] = /^content-disposition: form-data; name="([^"\r\n]+)"; filename="([^"\r\n]+)"\r\ncontent-type: ([^\r\n]+)\r\n\r\n/.exec(file) ?? [];
      if (all === undefined || name !== again) throw new Denied("step_mismatch");
      return JSON.stringify({ name, type: kind, base64: Buffer.from(file.slice(all.length), "latin1").toString("base64") });
    });
    // An empty list of files leaves no trace in the bytes, so both ways to write it count.
    const open = `{"${head[1]}":${told}`;
    return { digests: [`${open},"files":[${modules.join()}]}`, ...(modules.length === 0 ? [`${open}}`] : [])].map(sha256), value };
  } catch {
    return null;
  }
}

/** Which deployment is the newest. The same traffic can come back with another one. */
export function newestOf(result: Json): string | null {
  const all = isRecord(result) ? result["deployments"] : null;
  const first: Json | undefined = Array.isArray(all) ? all[0] : undefined;
  return isRecord(first) && typeof first["created_on"] === "string" ? digest([first["created_on"], typeof first["id"] === "string" ? first["id"] : null]) : null;
}

/** The traffic that a deployment request asks for, or null when it is not exactly such a request. */
export function trafficOf(raw: Uint8Array, nameOf: Named): Traffic | null {
  let body: Json;
  try {
    body = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(raw)) as Json;
  } catch {
    return null;
  }
  const versions = isRecord(body) ? body["versions"] : null;
  if (!isRecord(body) || !Array.isArray(versions)) return null;
  const traffic = versions.map((v: Json) => ({ version: isRecord(v) && typeof v["version_id"] === "string" ? nameOf(v["version_id"]) : "", percent: isRecord(v) ? (v["percentage"] as number) : NaN }));
  try {
    // Compared as a whole, so an extra field anywhere is a difference.
    const again = deploymentBody(traffic) as { versions: { version_id: string }[] };
    const mine = { ...body, versions: versions.map((v: Json, i) => ({ ...(v as object), version_id: again.versions[i]!.version_id })) };
    return digest(mine) === digest(again) ? traffic : null;
  } catch {
    return null;
  }
}

/** The state after each step. */
export const stateAfter = (plan: StepPlan, n: number): string => plan.steps[n + 1]?.state_digest ?? plan.desired_state_digest;

/**
 * Whether the steps are one of the sequences that this policy knows. A person approves the plan, and this makes sure
 * that what they read as "deploy" or "rollback" cannot be something else.
 */
export function checkSteps(plan: StepPlan, worker: string): void {
  const bad = (): never => {
    throw new Denied("steps_invalid");
  };
  const { steps, release } = plan;
  const allowed = Object.values(CHANGES).map((c) => c?.[`${plan.operation}:${plan.kind}`]).find((ids) => ids !== undefined);
  if (!allowed || !steps.every((s) => allowed.includes(s.operation))) bad();
  if (steps[0]!.state_digest !== plan.base_state_digest) bad();
  if (steps.reduce((sum, s) => sum + s.max_cost_microusd, 0) > plan.max_cost_microusd) bad();
  if (new Set(release.resource_keys).size !== release.resource_keys.length || release.resource_keys[release.position] !== plan.resource_key) bad();
  if (new Set(release.depends_on).size !== release.depends_on.length || !release.depends_on.every((d) => d < release.position)) bad();
  if ((plan.operation === "rollback") !== (plan.version_ref !== null)) bad();
  if (plan.operation !== "deploy" && plan.operation !== "rollback") {
    // One registered operation carries out each of the other changes, and no one can predict a state in between.
    if (steps.length !== 1 || steps[0]!.traffic !== null) bad();
    return;
  }
  const upload = plan.operation === "deploy";
  const moves = steps.slice(upload ? 1 : 0);
  if (upload && (steps[0]!.operation !== UPLOAD || steps[0]!.traffic !== null || steps[0]!.body_digest === null || steps[1]?.state_digest !== steps[0]!.state_digest)) bad();
  const goal = upload ? "$step:0" : plan.version_ref!;
  let share = 0;
  let beside: string | null = null;
  moves.forEach((step: Step, i) => {
    const traffic = step.traffic ?? bad();
    if (step.operation !== DEPLOYMENT || step.body_digest !== bodyDigest(deploymentBody(traffic))) bad();
    const mine = traffic.find((t) => t.version === goal);
    const other = traffic.find((t) => t.version !== goal);
    if (!mine || mine.percent <= share || traffic.reduce((sum, t) => sum + t.percent, 0) !== 100 || traffic.some((t) => t.percent === 0)) return bad();
    if (new Set(traffic.map((t) => t.version)).size !== traffic.length || other?.version.startsWith("$")) bad();
    if (other && beside !== null && other.version !== beside) bad();
    // A gradual deployment starts from one version that serves everything, and that version stays beside the new one.
    if (other && upload && beside === null && step.state_digest !== servingDigest(worker, [{ version: other.version, percent: 100 }])) bad();
    beside ??= other?.version ?? null;
    share = mine.percent;
    const after = servingDigest(worker, traffic);
    if (after !== stateAfter(plan, steps.length - moves.length + i) || after === step.state_digest) bad();
  });
  if (moves.length === 0 || share !== 100) bad();
}
