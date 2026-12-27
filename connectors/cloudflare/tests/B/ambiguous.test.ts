/**
 * A change of settings that is silent about a setting next to the ones it changes. Cloudflare's documentation does not
 * say what happens to that one, so the policy does not find out with somebody's Worker. integration: mock
 */
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import type { Json } from "../../index.ts";
import { ok as answer } from "../../testing.ts";
import { digest } from "../../policy/canonical.ts";
import type { StepPlan } from "../../policy/documents.ts";
import { besideOf, bodyDigest, leftOut, resourceDigest, stateFrom } from "../../policy/state.ts";
import { type Member, Releases, why } from "./release.ts";

type Shown = Record<string, any>;
const WORKER = { observability: { enabled: true }, logpush: false, bindings: [{ name: "DB" }] };
const QUEUE = { queue_name: "jobs", settings: { delivery_delay: 5, message_retention_period: 3600 } };
const ROUTE = { pattern: "example.com/*", script: "shop" };
const KINDS = {
  "worker-a": { kind: "worker", operation: "workers.settings.edit", shown: WORKER, body: { settings: { observability: { enabled: false }, logpush: false } }, inner: { observability: { enabled: false }, logpush: false } },
  "queue-a": { kind: "queue", operation: "queues.edit", shown: QUEUE, body: { queue_name: "jobs", settings: { delivery_delay: 6, message_retention_period: 3600 } }, inner: { queue_name: "jobs", settings: { delivery_delay: 6, message_retention_period: 3600 } } },
  "route-a": { kind: "worker_route", operation: "workers.routes.update", shown: ROUTE, body: { pattern: "example.com/*", script: "other" }, inner: { pattern: "example.com/*", script: "other" } },
} as const;
type Alias = keyof typeof KINDS;

/** One account with one resource in the state `shown`. `apply` is what the provider does with a change. */
function start(t: TestContext, alias: Alias, shown: Shown, apply: (now: Shown) => Shown = (now) => ({ ...now, ...structuredClone(KINDS[alias].inner) })) {
  const x = new Releases();
  t.after(x.close);
  const { kind, operation, body, inner } = KINDS[alias];
  const { ref, key, resource, profile } = x.worker(alias);
  const cell = { now: { id: resource.id, ...structuredClone(shown) } as Shown };
  x.cloud.fault = (r, done) => {
    if (r.method !== "GET") cell.now = apply(cell.now);
    return answer(r.method !== "GET" ? (done() as Json) : r.operationId.endsWith(".list") ? [cell.now] : cell.now);
  };
  x.setting = body as Json;
  const base = resourceDigest(operation, shown as Json)!;
  const plan = (): Member => {
    const made: StepPlan = x.stored({
      ...x.draft("worker-a", "demo-gefi", "deploy", [100]), operation: "update", kind, ref, resource_key: key, artifact_digest: null, base_state_digest: base, desired_state_digest: stateFrom(operation, inner as Json)!,
      profile_digest: digest(profile), release: { digest: digest(["ambiguous", alias, x.w.plans.size]), position: 0, resource_keys: [key], depends_on: [] },
      steps: [{ operation, state_digest: base, body_digest: bodyDigest(body as Json), traffic: null, max_cost_microusd: 0 }],
    });
    return { plan: made, approval: x.approve(made) };
  };
  return { x, cell, plan };
}
const names = (x: Releases): string[] => x.w.events().map((e) => e.event);

const LOSABLE: readonly [Alias, string, Shown][] = [
  ["worker-a", "observability.head_sampling_rate", { ...WORKER, observability: { enabled: true, head_sampling_rate: 0.1 } }],
  ["worker-a", "observability.logs", { ...WORKER, observability: { enabled: true, logs: { enabled: true, invocation_logs: false } } }],
  ["worker-a", "observability.traces", { ...WORKER, observability: { enabled: true, traces: { enabled: false } } }],
  ["worker-a", "observability.redact_query_string", { ...WORKER, observability: { enabled: true, redact_query_string: true } }],
  ["worker-a", "observability.something_new", { ...WORKER, observability: { enabled: true, something_new: 0 } }],
  ["queue-a", "settings.delivery_paused", { ...QUEUE, settings: { ...QUEUE.settings, delivery_paused: false } }],
  ["route-a", "request_limit_fail_open", { ...ROUTE, request_limit_fail_open: true }],
];

test("a setting that the update would leave out stops it before anything is sent, and the record names it", async (t) => {
  for (const [alias, path, shown] of LOSABLE) {
    const { x, plan } = start(t, alias, shown);
    assert.equal(why(await x.step(plan())), "source_changed", path);
    assert.equal(x.cloud.effects.length, 0, path);
    const refused = x.w.events().find((e) => e.event === "update_ambiguous")!;
    assert.deepEqual([refused.outcome, refused.reason], ["denied", "operation_denied"]);
    const kept = x.w.ledger.journal.evidence("demo-gefi", refused.record_digest!, x.w.now);
    assert.deepEqual(kept, { state: "present", body: { left_out: [path] } });
  }
});

test("a setting that is not set has nothing to lose, and one at the top of a PATCH is not mentioned at all", async (t) => {
  const { x, plan } = start(t, "worker-a", { ...WORKER, observability: { enabled: true, head_sampling_rate: null, logs: {}, traces: { destinations: [] } }, tail_consumers: [{ service: "tail" }] });
  assert.equal(why(await x.step(plan())), "ok");
  assert.equal(x.cloud.effects.length, 1);
  assert.deepEqual(leftOut("workers.settings.edit", { logpush: true, bindings: [1] }), []);
  assert.deepEqual(leftOut("queues.edit", null), []);
  assert.deepEqual(leftOut("dns.records.delete", { anything: 1 }), []);
  assert.deepEqual(leftOut("workers.settings.edit", { observability: "broken" }), []);
  assert.equal(resourceDigest("workers.settings.edit", { observability: "broken", logpush: true }), null, "and such a state counts as not seen");
});

test("a change that also moves something else is not done, also not after a look much later", async (t) => {
  const damage: readonly [string, (now: Shown) => Shown][] = [
    ["a binding is gone", (now) => ({ ...now, ...structuredClone(KINDS["worker-a"].inner), bindings: [] })],
    ["a setting appears", (now) => ({ ...now, ...structuredClone(KINDS["worker-a"].inner), observability: { enabled: false, head_sampling_rate: 1 } })],
    ["a setting is gone", ({ bindings: _, ...now }) => ({ ...now, ...structuredClone(KINDS["worker-a"].inner) })],
  ];
  for (const [name, apply] of damage) {
    const { x, cell, plan } = start(t, "worker-a", WORKER, apply);
    const m = plan();
    assert.notEqual(why(await x.step(m)), "ok", name);
    assert.deepEqual(x.states(m), ["unknown"], name);
    assert.ok(names(x).includes("step_side_effect"), name);
    // A later look finds the wanted state again, and still the damage.
    x.w.now += 200;
    const other = plan();
    assert.notEqual(why(await x.step(other)), "ok", name);
    assert.deepEqual([x.states(m), x.cloud.effects.length], [["unknown"], 1], name);
    // Somebody repairs it by hand. Now the look settles the step.
    cell.now = { id: cell.now["id"], ...WORKER, ...structuredClone(KINDS["worker-a"].inner) };
    const seen = await x.call("cf_inspect", { ref: x.w.ref("worker-a"), view: "config" }, x.context(), { ...x.ports, handlers: { cf_inspect: async (_i, scope) => {
      await scope.gateway.read("workers.settings.get", { target: scope.targets[0]! });
      return { data: { resource: { ref: scope.targets[0]!.ref, kind: "worker", label: "x", revision: null }, view: "config", fields: [], items: [], edges: [] } };
    } } });
    assert.equal(why(seen), "ok");
    assert.deepEqual(x.states(m), ["done"], name);
  }
});

test("times and tags may move, and the order of the keys means nothing", () => {
  const one = { id: "a", modified_on: "1", etag: "x", logpush: true, observability: { enabled: true }, limits: { cpu_ms: 1.5, a: 2 } };
  const two = { limits: { a: 2, cpu_ms: 1.5 }, observability: { enabled: false }, logpush: false, etag: "y", modified_on: "2", id: "a" };
  assert.equal(besideOf("workers.settings.edit", one), besideOf("workers.settings.edit", two));
  assert.notEqual(besideOf("workers.settings.edit", one), besideOf("workers.settings.edit", { ...two, limits: { a: 2 } }));
  assert.equal(besideOf("workers.deployments.create", one), null);
});

test("a plan without steps gets no exception: it needs the policy's own look and an unambiguous update", async (t) => {
  const run = async (shown: Shown, looks: boolean) => {
    const { x } = start(t, "worker-a", shown);
    const { ref, key, profile } = x.worker("worker-a");
    const operation = "workers.settings.edit";
    const plan = { contract: "gefi.cloudflare.plan.v1", project: "demo-gefi", environment: "dev", profile_digest: digest(profile), operation: "update", kind: "worker", ref, resource_key: key,
      base_state_digest: digest("told"), desired_state_digest: digest("wanted"), artifact_digest: null, max_cost_microusd: 0, created_at: x.draft("worker-a", "demo-gefi", "deploy", [100]).created_at, expires_at: x.draft("worker-a", "demo-gefi", "deploy", [100]).expires_at };
    x.stored(plan as never);
    x.handler = async (scope, _plan, target) => {
      if (looks) await scope.gateway.read("workers.settings.get", { target });
      await scope.gateway.mutate(operation, { target, body: x.setting, observedDigest: digest("told") });
    };
    const result = why(await x.step({ plan: plan as never, approval: x.approve(plan as never) }));
    return { result, effects: x.cloud.effects.length, reason: x.w.events().find((e) => e.event === "connector_change" && e.outcome === "denied")?.reason };
  };
  assert.deepEqual(await run(LOSABLE[0]![2], true), { result: "source_changed", effects: 0, reason: "operation_denied" });
  assert.equal((await run(WORKER, false)).effects, 0, "Session A's gateway refuses this one first");
  assert.equal((await run(WORKER, true)).effects, 1);
});
