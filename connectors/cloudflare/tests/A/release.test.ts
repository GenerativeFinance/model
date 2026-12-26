import assert from "node:assert/strict";
import { test } from "node:test";
import { bodyDigestOf, createConnector, deploymentBody, digest, plannedVersion, resourceKeyOf, servingDigest, StepPlan, stepPlanOf, versionRefOf } from "../../index.ts";
import type { HandlerScope, HostContextInput, Json, Ports, ProviderResponse, ResourceBinding, Result, Serving, ToolHandlers, ToolName } from "../../index.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, DemoPolicy, ManualClock, MemoryJournal, MemoryPlans, MockTransport, ok, RESOURCES, respond } from "../../testing.ts";

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const [OLD, NEW] = [id(11), id(12)];
const ref = `ref_${"a".repeat(40)}`;
const target: ResourceBinding = { ...RESOURCES.find((r) => r.ref === "ref-a")!, ref };
const resources = [...RESOURCES.filter((r) => r.ref !== "ref-a"), target];
const ARTIFACT = "2".repeat(64);
const UPLOAD: Json = { metadata: { main_module: "index.js" }, files: [{ name: "index.js", type: "application/javascript+module", base64: "YQ==" }] };
const old = versionRefOf(target, OLD);
const base: readonly Serving[] = [{ version: old, percent: 100 }];
const tenth: readonly Serving[] = [{ version: plannedVersion(0), percent: 10 }, { version: old, percent: 90 }];
const full: readonly Serving[] = [{ version: plannedVersion(0), percent: 100 }];
const state = (serving: readonly Serving[]) => servingDigest(target.nativeId, serving);
const move = (from: readonly Serving[], to: readonly Serving[]) =>
  ({ operation: "workers.deployments.create", state_digest: state(from), body_digest: bodyDigestOf(deploymentBody(to)), traffic: [...to], max_cost_microusd: 0 });
const plan: StepPlan = {
  contract: "gefi.cloudflare.plan.v2", project: "demo-gefi", environment: "dev", profile_digest: "1".repeat(64), operation: "deploy", kind: "worker", ref,
  resource_key: resourceKeyOf(target), base_state_digest: state(base), desired_state_digest: state(full), artifact_digest: ARTIFACT, max_cost_microusd: 0,
  created_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T01:00:00Z", version_ref: null, recovers: null,
  release: { digest: "3".repeat(64), position: 0, resource_keys: [resourceKeyOf(target)], depends_on: [] },
  steps: [{ operation: "workers.versions.create", state_digest: state(base), body_digest: bodyDigestOf(UPLOAD), traffic: null, max_cost_microusd: 0 }, move(base, tenth), move(tenth, full)],
};
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);
const DONE = { data: { jobRef: "job-1", targetVersion: "version-1", verificationRef: null } };

interface Setup { document?: Json; reply?: (operation: string) => ProviderResponse | Error | "hang"; tool?: ToolName; input?: object; over?: Partial<Ports>; context?: Partial<HostContextInput> }
function setup(work: (scope: HandlerScope) => Promise<unknown>, { document = plan as unknown as Json, reply, tool = "cf_deploy", input = {}, over = {}, context = {} }: Setup = {}) {
  const transport = new MockTransport((request) => (request.method === "GET" ? ok({ deployments: [] }) : (reply?.(request.operationId) ?? ok({ id: NEW }))));
  const plans = new MemoryPlans();
  plans.plans.set(digest(document), document);
  const policy = new DemoPolicy({ approve: tool === "cf_apply" ? "X" : "D" });
  const handler = async (_: unknown, scope: HandlerScope) => { await work(scope); return DONE; };
  const ports = demoPorts(transport, { policy, plans, handlers: { [tool]: handler } as ToolHandlers, ...over });
  const connector = createConnector({ clock: new ManualClock(20_000), enabledOperations: ["workers.versions.create", "workers.deployments.create"] });
  const own = tool === "cf_deploy" ? { bundleDigest: ARTIFACT } : {};
  const run = () => connector.invoke(demoContext({ resources, capabilities: ["R", "D", "H", "X"], ...context }), {
    tool, input: { ...common(), planDigest: digest(document), approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef", ...own, ...input },
  }, ports);
  return { run, policy, changes: () => transport.requests.filter((request) => request.method !== "GET"), requests: transport.requests, last: () => (ports.journal as MemoryJournal).records.at(-1) };
}
const look = (scope: HandlerScope) => scope.gateway.read("workers.deployments.list", { target: scope.resolve(ref)! });
const upload = async (scope: HandlerScope, body: Json = UPLOAD, from = base) => {
  await look(scope);
  return scope.gateway.mutate("workers.versions.create", { target: scope.resolve(ref)!, observedDigest: state(from), body, query: { bindings_inherit: "strict" } });
};
const deploy = async (scope: HandlerScope, from: readonly Serving[], versions: readonly (readonly [string, number])[], more: object = {}) => {
  await look(scope);
  const body = { strategy: "percentage", versions: versions.map(([version_id, percentage]) => ({ version_id, percentage })), ...more };
  return scope.gateway.mutate("workers.deployments.create", { target: scope.resolve(ref)!, observedDigest: state(from), body });
};

test("changes that are steps of the plan are sent and recorded with their place", async () => {
  const { run, policy, changes, last } = setup(async (scope) => { await upload(scope); await deploy(scope, base, [[NEW, 10], [OLD, 90]]); });
  assert.equal(reason(await run()), "ok");
  assert.equal(new URL(changes()[0]!.url).search, "?bindings_inherit=strict");
  assert.equal(policy.changes.length, 2);
  assert.deepEqual(last()?.changes?.map((change) => [change.step, change.operation, change.outcome]), [[0, "workers.versions.create", "accepted"], [1, "workers.deployments.create", "accepted"]]);
  assert.ok(![OLD, NEW, ACCOUNT_ID].some((each) => JSON.stringify(last()).includes(each)));
});

test("a later call goes on with the next step", async () => {
  const { run, last } = setup((scope) => deploy(scope, tenth, [[NEW, 100]]));
  assert.equal(reason(await run()), "ok");
  assert.equal(last()?.changes?.[0]?.step, 2);
  // The uploaded version may also be called by its own handle, but only by the one that the request then names.
  const byHandle = (n: string): readonly Serving[] => [{ version: versionRefOf(target, n), percent: 10 }, { version: old, percent: 90 }];
  const named = setup((scope) => deploy(scope, byHandle(NEW), [[NEW, 100]]));
  assert.equal(reason(await named.run()), "ok");
  assert.equal(named.last()?.changes?.[0]?.step, 2);
  const other = setup((scope) => deploy(scope, byHandle(id(13)), [[NEW, 100]]));
  assert.equal(reason(await other.run()), "source_changed");
  assert.equal(other.changes().length, 0);
});

test("a change that is no step of the plan is never sent", async (t) => {
  const cases: Readonly<Record<string, readonly [(scope: HandlerScope) => Promise<unknown>, string]>> = {
    "another upload": [(scope) => upload(scope, { ...(UPLOAD as object), files: [] }), "approval_mismatch"],
    "a state that nobody approved": [(scope) => upload(scope, UPLOAD, full), "source_changed"],
    "more traffic than approved": [(scope) => deploy(scope, base, [[NEW, 50], [OLD, 50]]), "approval_mismatch"],
    "all traffic at once": [(scope) => deploy(scope, base, [[NEW, 100]]), "approval_mismatch"],
    "the versions the other way round": [(scope) => deploy(scope, base, [[OLD, 10], [NEW, 90]]), "approval_mismatch"],
    "two unknown versions": [(scope) => deploy(scope, base, [[NEW, 10], [id(13), 90]]), "approval_mismatch"],
    "a name in place of an identifier": [(scope) => deploy(scope, base, [["$step:0", 10], [OLD, 90]]), "approval_mismatch"],
    "a field that nobody approved": [(scope) => deploy(scope, base, [[NEW, 10], [OLD, 90]], { annotations: {} }), "approval_mismatch"],
    "another Worker": [async (scope) => {
      const other = scope.context.resources.find((r) => r.ref === "worker-b")!;
      await scope.gateway.read("workers.deployments.list", { target: other });
      await scope.gateway.mutate("workers.versions.create", { target: other, observedDigest: state(base), body: UPLOAD });
    }, "resource_not_assigned"],
    "without looking first": [({ gateway, resolve }) => gateway.mutate("workers.versions.create", { target: resolve(ref)!, observedDigest: state(base), body: UPLOAD }), "state_not_read"],
  };
  const context = { resources: [...resources, { ...target, ref: "worker-b", nativeId: "worker-b" }] };
  for (const [name, [work, expected]] of Object.entries(cases)) {
    await t.test(name, async () => {
      const { run, changes, policy } = setup(work, { context });
      assert.equal(reason(await run()), expected);
      assert.equal(changes().length, 0);
      assert.equal(policy.changes.length, expected === "state_not_read" ? 0 : 1, "policy hears of the attempt as well");
    });
  }
});

test("what is sent is what was approved, even if the handler's object changes", async (t) => {
  const approved = () => ({ strategy: "percentage", versions: [{ version_id: NEW, percentage: 10 }, { version_id: OLD, percentage: 90 }] });
  const other = { strategy: "percentage", versions: [{ version_id: NEW, percentage: 100 }] };
  const send = (scope: HandlerScope, input: object) =>
    scope.gateway.mutate("workers.deployments.create", { target: scope.resolve(ref)!, observedDigest: state(base), body: approved(), ...input });
  /** Gives the first value once and the second one from then on. */
  const turning = (name: string, first: unknown, then: unknown, rest: object = {}) => {
    let asked = 0;
    return Object.defineProperty(rest, name, { enumerable: true, get: () => (asked++ === 0 ? first : then) });
  };
  const cases: Readonly<Record<string, (scope: HandlerScope) => Promise<unknown>>> = {
    "changed after the call": (scope) => {
      const body = approved();
      const running = send(scope, { body });
      body.versions = other.versions;
      return running;
    },
    "a hidden toJSON that changes its answer": (scope) => {
      let asked = 0;
      return send(scope, { body: Object.defineProperty({ ...other }, "toJSON", { enumerable: false, value: () => (asked++ === 0 ? approved() : other) }) });
    },
    "a hidden toJSON that hides other fields": (scope) => send(scope, { body: Object.defineProperty({ ...other }, "toJSON", { enumerable: false, value: approved }) }),
    "a field that changes when it is read": (scope) => send(scope, { body: turning("versions", approved().versions, other.versions, { strategy: "percentage" }) }),
    "an input that changes when it is read": (scope) => {
      const input = turning("body", approved(), other);
      return scope.gateway.mutate("workers.deployments.create", Object.assign(input, { target: scope.resolve(ref)!, observedDigest: state(base) }) as never);
    },
  };
  // Without steps only policy knows the approved body, so its digest has to be the digest of what is sent.
  const { steps: _steps, release: _release, version_ref: _version, recovers: _recovers, ...rest } = plan;
  const single = { ...rest, contract: "gefi.cloudflare.plan.v1" } as unknown as Json;
  for (const [kind, document] of Object.entries({ "with steps": plan as unknown as Json, "without steps": single })) {
    for (const [name, work] of Object.entries(cases)) {
      await t.test(`${name}, ${kind}`, async () => {
        const { run, changes, policy } = setup(async (scope) => { await look(scope); await work(scope); }, { document });
        assert.equal(reason(await run()), "ok");
        assert.equal(policy.changes[0]?.bodyDigest, bodyDigestOf(approved()));
        assert.deepEqual(changes().map((request) => JSON.parse(Buffer.from(request.body!).toString())), [approved()]);
      });
    }
  }
  await t.test("a body that is no JSON is refused before policy is asked", async () => {
    const loop: Record<string, unknown> = {};
    loop["self"] = loop;
    for (const body of [loop, () => 1, 1n]) {
      const { run, changes, policy } = setup(async (scope) => { await look(scope); await send(scope, { body }); });
      assert.equal(reason(await run()), "request_malformed");
      assert.equal(policy.changes.length, 0);
      assert.equal(changes().length, 0);
    }
  });
});

test("a plan that does not fit the call ends it, although policy would allow it", async (t) => {
  const with_ = (over: object) => ({ ...plan, ...over }) as unknown as Json;
  const cases: Readonly<Record<string, readonly [Setup, string]>> = {
    "a rollback through cf_deploy": [{ document: with_({ operation: "rollback", version_ref: old }) }, "plan_changed"],
    "a deployment through cf_apply": [{ tool: "cf_apply" }, "unsupported_operation"],
    "another project": [{ document: with_({ project: "demo-other" }) }, "profile_mismatch"],
    "another environment": [{ document: with_({ environment: "prod" }) }, "profile_mismatch"],
    "another resource behind the handle": [{ document: with_({ resource_key: "9".repeat(64) }) }, "resource_not_assigned"],
    "an unknown handle": [{ document: with_({ ref: `ref_${"b".repeat(40)}` }) }, "resource_not_assigned"],
    expired: [{ document: with_({ expires_at: "2026-01-01T00:00:00Z", created_at: "2025-12-31T00:00:00Z" }) }, "plan_changed"],
    "another bundle": [{ input: { bundleDigest: "8".repeat(64) } }, "approval_mismatch"],
    "an extra field": [{ document: with_({ note: "x" }) }, "plan_changed"],
    "no steps": [{ document: with_({ steps: [] }) }, "plan_changed"],
    "a later version": [{ document: with_({ contract: "gefi.cloudflare.plan.v3" }) }, "unsupported_version"],
  };
  for (const [name, [options, expected]] of Object.entries(cases)) {
    await t.test(name, async () => {
      const { run, requests, policy } = setup(async () => undefined, options);
      let asked = 0;
      const authorize = policy.authorize;
      policy.authorize = (...args) => { asked += 1; return authorize(...args); };
      assert.equal(reason(await run()), expected);
      assert.deepEqual([requests.length, asked], [0, 1], "policy hears of it, and nothing is sent");
    });
  }
});

test("the journal says what became of each change, whatever the handler says", async () => {
  for (const [answer, outcome, status] of [
    ["hang", "unknown", null], [new Error("ECONNRESET"), "unknown", null], [respond(502, ""), "unknown", 502], [respond(200, "{"), "unknown", null],
    [respond(400, '{"success":false,"errors":[{"code":10057}]}'), "refused", 400],
  ] as const) {
    const { run, changes, last } = setup(async (scope) => {
      await upload(scope);
      // The handler hides the failure and tries to go on.
      await deploy(scope, base, [[NEW, 10], [OLD, 90]]).catch(() => undefined);
      await deploy(scope, tenth, [[NEW, 100]]).catch(() => undefined);
    }, { reply: (operation) => (operation === "workers.deployments.create" ? answer : ok({ id: NEW })) });
    await run();
    const [first, second] = last()!.changes!;
    assert.deepEqual([first?.outcome, second?.outcome, second?.provider?.status ?? null], ["accepted", outcome, status]);
    assert.equal(changes().length, 2);
  }
});

test("a plan port hears for which tool it is asked", async () => {
  const seen: string[] = [];
  const { run } = setup(upload, { over: { plans: { get: async (_, __, tool) => { seen.push(tool ?? "none"); return plan as unknown as Json; } } } });
  await run();
  assert.deepEqual(seen, ["cf_deploy"]);
});

test("one call has one signal, and its decision, key and outcome come in a fixed order", async () => {
  // Session B's policy relies on both to tell which call a request belongs to.
  const signals = new Set<AbortSignal>();
  const order: string[] = [];
  const transport = new MockTransport((request) => (request.method === "GET" ? ok({ deployments: [] }) : ok({ id: NEW })));
  const plain = demoPorts(transport);
  const policy = new DemoPolicy({ approve: "D" });
  const { run } = setup(upload, {
    over: {
      transport: { integration: "mock", send: (request, signal) => { signals.add(signal); return transport.send(request); } },
      credentials: { headersFor: async (context, about, signal) => { void context; void about; signals.add(signal); return { authorization: "Bearer synthetic" }; } },
      policy: { authorize: (request, signal) => { signals.add(signal); return policy.authorize(request, signal); }, isCurrent: policy.isCurrent, beforeChange: async () => true },
      journal: { append: async (record) => { order.push(record.phase); return { auditId: "audit-1" }; } },
      replay: { claim: async (...args) => { order.push("claim"); return plain.replay!.claim(...args); }, finish: async (...args) => { order.push("finish"); return plain.replay!.finish(...args); } },
    },
  });
  assert.equal(reason(await run()), "ok");
  assert.equal(signals.size, 1);
  assert.deepEqual(order, ["claim", "decision", "finish", "outcome"]);
});

test("version 1 is read as before", () => {
  const { steps: _s, release: _r, recovers: _c, version_ref: _v, ...fields } = plan;
  assert.equal(stepPlanOf({ ...fields, contract: "gefi.cloudflare.plan.v1" }), null);
  assert.throws(() => stepPlanOf({ ...fields, contract: "gefi.cloudflare.plan.v1", steps: [] }));
  assert.equal(stepPlanOf({ contract: "demo.plan" }), null);
});
