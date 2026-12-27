/** Refusals that Session A's connector normally makes unnecessary, asked directly. integration: mock */
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import type { Json, ProviderRequest } from "../../index.ts";
import { digest } from "../../policy/canonical.ts";
import { asksOnlyFor, inside } from "../../policy/connector.ts";
import { besideOf, DEPLOYMENT, outgoingOf, resourceDigest, servingOf } from "../../policy/state.ts";
import { DOCUMENTS } from "../../transport/providers/graphql.ts";
import { Releases, why } from "./release.ts";

const ACCOUNT = "a".repeat(32);
const API = "https://api.cloudflare.com/client/v4";

test("what serves is taken only from a list that visibly begins with the newest deployment", () => {
  const at = (minute: number, versions: unknown = [{ version_id: "v", percentage: 100 }]) => ({ created_on: `2026-01-01T00:${String(minute).padStart(2, "0")}:00Z`, versions });
  const read = (deployments: unknown) => servingOf({ deployments } as Json, (v) => v);
  assert.deepEqual(read([at(2), at(1)]), [{ version: "v", percent: 100 }]);
  const unclear: Record<string, unknown> = {
    "no list": undefined, "not a list": { 0: at(1), length: 1 }, "an empty list": [], "the oldest first": [at(1), at(2)], "two at the same time": [at(1), at(1)], "one without a time": [{ versions: at(1).versions }],
    "a time that is none": [{ ...at(1), created_on: "yesterday" }], "a later one without a time": [at(2), { versions: [] }], "no versions": [at(1, null)], "versions that are no list": [at(1, { version_id: "v" })],
    "an empty list of versions": [at(1, [])], "a share that is no whole number": [at(1, [{ version_id: "v", percentage: 99.5 }])], "a version twice": [at(1, [{ version_id: "v", percentage: 50 }, { version_id: "v", percentage: 50 }])],
  };
  for (const [name, list] of Object.entries(unclear)) assert.equal(read(list), null, name);
  assert.equal(servingOf(null, (v) => v), null);
});

test("a state with an empty name or a broken number counts as not seen", () => {
  const queue = (name: unknown, delay: unknown) => resourceDigest("queues.edit", { queue_name: name, settings: { delivery_delay: delay, message_retention_period: 60 } } as Json);
  assert.notEqual(queue("jobs", 5), null);
  for (const [name, delay] of [["", 5], ["jobs", 5.5], ["jobs", 2 ** 53], ["jobs", "5"]]) assert.equal(queue(name, delay), null, `${name} ${delay}`);
  assert.equal(resourceDigest("queues.delete", null), null, "a resource that is not there has no state");
  for (const nothing of [null, "text", []] as Json[]) assert.equal(besideOf("queues.edit", nothing), null);
});

test("an address must be the operation's own, in every part", () => {
  const path = "/accounts/{account_id}/workers/scripts/{script_name}/versions/{version_id}";
  const good = `${API}/accounts/${ACCOUNT}/workers/scripts/shop/versions/v1`;
  const ok = (url: string) => inside(url, path, ACCOUNT, null, "shop");
  assert.ok(ok(good));
  const bad = [
    good.replace("//", "//:word@"), good.replace("//", "//user@"), `${good}#part`, good.replace("v1", "v1%2f..%2f..%2fsecrets"), good.replace("v1", "v1%5csecrets"), good.replace("v1", "%2e%2e%2e"),
    good.replace("v1", ""), good.replace(ACCOUNT, "b".repeat(32)), good.replace("shop", "other"),
  ];
  for (const url of bad) assert.equal(ok(url), false, url);
});

test("an analytics query must be one of the known shape, with its values in variables", () => {
  const ask = (query: unknown, variables: unknown, zone: string | null = null, id: string | null = "shop"): boolean =>
    asksOnlyFor({ operationId: "x", audience: "graphql", method: "POST", url: `${API}/graphql`, headers: {}, body: Buffer.from(JSON.stringify({ query, variables })) } as ProviderRequest, ACCOUNT, zone, id);
  const q = DOCUMENTS["graphql.workers.invocations"]!.text;
  const mine = { tag: ACCOUNT, scriptName: "shop" };
  assert.ok(ask(q, mine));
  assert.equal(ask(5, mine), false, "a query that is no text");
  assert.equal(asksOnlyFor({ operationId: "x", audience: "graphql", method: "POST", url: `${API}/graphql`, headers: {}, body: Buffer.from("5") }, ACCOUNT, null, "shop"), false, "a body that is no object");
  for (const none of [null, "text", 5, undefined]) assert.equal(ask(q, none), false, "variables that are none");
  assert.equal(ask(q.replace("viewer {", "viewer { x } viewer {"), mine), false, "asked twice");
  assert.equal(ask(q.replace("viewer {", "viewer { zones { x }"), mine), false, "a second scope without a filter");
  assert.equal(ask(q.replace("dimensions {", "accounts { x } dimensions {"), mine), false, "and after the first one");
  assert.equal(ask(q.replace("accountTag: $tag", "accountTag: $scriptName"), mine), false, "the scope takes another variable");
  assert.equal(ask(q.replace("accountTag: $tag", "accountTag_neq: $tag"), mine), false, "every account but this one");
  const events = DOCUMENTS["graphql.zones.firewall_events"]!.text;
  assert.ok(ask(events, { tag: "z" }, "z", null));
  assert.equal(ask(events, { tag: "z" }, "other", null), false);
  assert.equal(ask(events, {}, null, null), false, "no zone at all");
  assert.equal(ask(events, { tag: "z" }, "z", "shop"), false, "the events of a zone are not those of one Worker");
});

function start(t: TestContext): Releases {
  const x = new Releases();
  t.after(x.close);
  return x;
}

test("the look of the host shows what serves on a Worker, and nothing else", async (t) => {
  const x = start(t);
  const target = x.context().resources.find((r) => r.ref === x.w.ref("worker-a"))!;
  let reads = 0;
  const look = (view: string, kind = "worker", value: Json = { deployments: [] }) =>
    x.authority.look({ view } as never, { targets: [{ ...target, kind }], gateway: { read: async () => (reads++, { value }) } } as never);
  await assert.rejects(look("config"), { code: "operation_unregistered" });
  await assert.rejects(look("deployments", "queue"), { code: "operation_unregistered" });
  assert.equal(reads, 0);
  await assert.rejects(look("deployments"), { code: "observation_missing" });
});

test("the policy decides on its own what a tool call may ask for", async (t) => {
  const x = start(t);
  const { policy, credentials } = x.authority.ports;
  const never = undefined as unknown as AbortSignal;
  const c = x.context();
  const at = (alias: string) => c.resources.find((r) => r.ref === x.w.ref(alias))!;
  const read = (edit: object = {}) => policy.authorize({ context: c, call: { tool: "cf_inspect", input: { ...x.common(), ref: x.w.ref("worker-a"), view: "config" } }, privilege: "R", operations: ["workers.settings.get"], targets: [at("worker-a")], subject: null, plan: null, ...edit } as never, never);
  const allowed = await read();
  assert.ok(allowed.decision === "allow");
  for (const privilege of ["P", "D", "H", "X"]) assert.equal((await read({ privilege })).decision, "deny", privilege);
  assert.equal((await read({ targets: [at("worker-a"), at("queue-a")] })).decision, "deny", "targets of two kinds");
  assert.equal((await read({ targets: [{ ...at("worker-a"), kind: "constructor" }] })).decision, "deny", "a kind that nobody registered");

  // The credential of a read is for its own address and kind of request.
  const { account, resource } = x.worker();
  const rest = { operationId: "workers.settings.get", audience: "rest", method: "GET", url: `${API}/accounts/${account}/workers/scripts/${resource.id}/settings`, headers: {}, body: null };
  const headers = (edit: object) => credentials.headersFor(c, { permission: "Workers Metadata Read-Only", request: { ...rest, ...edit } } as never, never);
  const query = { query: DOCUMENTS["graphql.workers.invocations"]!.text, variables: { tag: account, scriptName: resource.id } };
  await assert.rejects(headers({ audience: "graphql", url: `${API}/graphql`, body: Buffer.from(JSON.stringify(query)) }), { code: "resource_unknown" });
  assert.ok((await headers({}))["authorization"]);
  // A read that has its credential is still no change.
  for (const operationId of ["workers.settings.get", DEPLOYMENT]) assert.equal(await policy.beforeChange(c, allowed, { operationId, target: at("worker-a"), observedDigest: digest("x"), bodyDigest: null }), false, operationId);
});

test("a rollback names the version that its plan restores", async (t) => {
  const x = start(t);
  const old = x.serving()[0]!.version;
  assert.equal((await x.step(x.single([100]))).status, "ok");
  const [plan] = x.release([x.draft("worker-a", "demo-gefi", "rollback", [100], old)]);
  const m = { plan: plan!, approval: x.approve(plan!) };
  const c = x.context();
  const ask = (versionRef: string) => x.authority.ports.policy.authorize({
    context: c, call: { tool: "cf_rollback", input: { ...x.common(), ...x.input(m), versionRef } }, privilege: "D", operations: ["workers.deployments.list", DEPLOYMENT], targets: [c.resources.find((r) => r.ref === plan!.ref)!],
    subject: { tool: "cf_rollback", actor: "demo-gefi-agent", project: "demo-gefi", profile: "demo-gefi", env: "dev", change: {} }, plan: plan as unknown as Json,
  } as never, undefined as unknown as AbortSignal); // prettier-ignore
  const other = await ask(`ref_${"0".repeat(40)}`);
  assert.ok(other.decision === "deny");
  assert.equal(other.reason, "approval_mismatch");
  assert.equal((await ask(old)).decision, "allow");
});

test("a plan without steps is held to a fresh look of this very call", async (t) => {
  const operation = "workers.settings.edit";
  const run = async (before: (x: Releases, read: () => Promise<unknown>) => Promise<void>) => {
    const x = start(t);
    const shown: Json = { observability: { enabled: true }, logpush: false };
    x.cloud.fault = (r) => (r.operationId === "workers.settings.get" ? { status: 200, headers: { "content-type": "application/json" }, body: (async function* () { yield Buffer.from(JSON.stringify({ success: true, errors: [], messages: [], result: shown })); })() } : undefined);
    const { ref, key, profile } = x.worker("worker-a");
    const { created_at, expires_at } = x.draft("worker-a", "demo-gefi", "deploy", [100]);
    const plan = { contract: "gefi.cloudflare.plan.v1", project: "demo-gefi", environment: "dev", profile_digest: digest(profile), operation: "update", kind: "worker", ref, resource_key: key,
      base_state_digest: digest("told"), desired_state_digest: digest("wanted"), artifact_digest: null, max_cost_microusd: 0, created_at, expires_at }; // prettier-ignore
    x.stored(plan as never);
    x.handler = async (scope, _plan, target) => {
      await scope.gateway.read("workers.deployments.list", { target });
      await before(x, () => scope.gateway.read("workers.settings.get", { target }));
      await scope.gateway.mutate(operation, { target, body: { settings: { observability: { enabled: false }, logpush: false } }, observedDigest: digest("told") });
    };
    await x.step({ plan: plan as never, approval: x.approve(plan as never) });
    return { effects: x.cloud.effects.length, reason: x.w.events().find((e) => e.event === "connector_change" && e.outcome === "denied")?.reason };
  };
  const refused = { effects: 0, reason: "observation_missing" };
  assert.equal((await run(async (_x, read) => void (await read()))).effects, 1);
  assert.equal((await run(async (x, read) => { await read(); x.w.now += 14; })).effects, 1, "the last second in which it counts");
  assert.deepEqual(await run(async (x, read) => { await read(); x.w.now += 15; }), refused, "too old");
  assert.deepEqual(await run(async () => undefined), refused, "only something else was read");
  assert.deepEqual(await run(async (x, read) => {
    await read();
    const look = async (_i: unknown, scope: any) => { await scope.gateway.read("workers.settings.get", { target: scope.targets[0] }); return { data: { resource: { ref: scope.targets[0].ref, kind: "worker", label: "x", revision: null }, view: "config", fields: [], items: [], edges: [] } }; };
    await x.call("cf_inspect", { ref: x.w.ref("worker-a"), view: "config" }, x.context(), { ...x.ports, handlers: { cf_inspect: look } as never });
  }), refused, "another call looked last");
});

test("a misspelt withdrawal is refused aloud", (t) => {
  const { w } = start(t);
  for (const [node, identity] of [["constructor", "x"], ["nothing", "x"], ["principal", "Not A Name"]]) assert.throws(() => w.withdraw(node as never, identity!), { name: "Denied" });
});

test("a form that is not exactly the one that Session A writes cannot be compared, so it is no body", () => {
  const b = `gefi-${"0".repeat(40)}`;
  const type = `multipart/form-data; boundary=${b}`;
  const part = 'content-disposition: form-data; name="metadata"\r\ncontent-type: application/json\r\n\r\n{}';
  const good = `--${b}\r\n${part}\r\n--${b}--\r\n`;
  const read = (text: string, as: string | undefined = type) => outgoingOf(Buffer.from(text, "latin1"), as);
  assert.ok(read(good));
  const bad: Record<string, string> = {
    "something before it": `x${good}`, "a hidden first part": `--${b}\n${part}\r\n--${b}--\r\n`, "something after it": `${good}x`, "the boundary inside": good.replace("{}", `{"a":"${b}"}`), "no configuration first": good.replace("metadata", "other"),
    "no JSON": good.replace("{}", "{"),
  };
  for (const [name, text] of Object.entries(bad)) assert.equal(read(text), null, name);
  for (const other of [undefined, "text/plain", "multipart/form-data; boundary=x", `${type}; charset=utf-8`]) assert.equal(outgoingOf(Buffer.from(good), other), null, String(other));
});

test("a reviewer who was withdrawn makes the approval invalid, and the caller hears that", async (t) => {
  const x = start(t);
  const m = x.single([100]);
  x.w.withdraw("principal", "reviewer-one");
  assert.equal(why(await x.step(m)), "approval_mismatch");
  assert.equal(x.cloud.effects.length, 0);
});
