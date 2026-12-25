import assert from "node:assert/strict";
import { test } from "node:test";
import { buildReleasePlan, createConnector, digest, plannedVersion, ReleasePlan, releasePlanOf, servingDigest, versionRefOf } from "../../index.ts";
import type { HandlerScope, HealthPort, Json, Ports, ProviderRequest, ProviderResponse, ReleaseInput, Result, ToolHandlers } from "../../index.ts";
import { common, demoContext, demoPorts, DemoPolicy, ManualClock, MemoryJournal, MemoryPlans, MockTransport, ok, RESOURCES, respond } from "../../testing.ts";

const target = RESOURCES.find((r) => r.ref === "ref-a")!;
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const [OLD, NEW, OTHER] = [id(11), id(12), id(13)];
const ARTIFACT = "2".repeat(64);
const UPLOAD: Json = { metadata: { main_module: "index.js", bindings: [{ type: "inherit", name: "DB" }] }, files: [{ name: "index.js", type: "application/javascript+module", base64: "YQ==" }] };
const planInput = (over: Partial<ReleaseInput> = {}): ReleaseInput => ({
  project: "demo-gefi", profileDigest: "1".repeat(64), target, baseVersion: versionRefOf(target, OLD), artifactDigest: ARTIFACT, upload: UPLOAD,
  percents: [100], check: "check-a", compatibilityDigest: "4".repeat(64), maxCostMicrousd: 0, createdAt: "2026-01-01T00:00:00Z", expiresAt: "2026-01-01T01:00:00Z", ...over,
});
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);

/** A provider that keeps versions and deployments, and that a test can make misbehave. */
class Provider {
  versions = [OLD];
  deployments = [[{ version_id: OLD, percentage: 100 }]];
  fault: ((request: ProviderRequest, apply: () => ProviderResponse) => ProviderResponse | Error | "hang") | null = null;
  answer = (request: ProviderRequest) => (this.fault ? this.fault(request, () => this.apply(request)) : this.apply(request));
  apply(request: ProviderRequest): ProviderResponse {
    const { pathname } = new URL(request.url);
    if (request.method === "GET") {
      return pathname.endsWith("/versions")
        ? ok({ items: this.versions.map((each, index) => ({ id: each, number: index + 1 })).reverse() })
        : ok({ deployments: this.deployments.map((versions, index) => ({ id: id(100 + index), created_on: new Date(Date.UTC(2026, 0, 1, 0, index)).toISOString(), versions })).reverse() });
    }
    if (pathname.endsWith("/versions")) {
      this.versions.push(NEW);
      return ok({ id: NEW, number: this.versions.length });
    }
    const { versions } = JSON.parse(Buffer.from(request.body!).toString()) as { versions: { version_id: string; percentage: number }[] };
    this.deployments.push(versions);
    return ok({ id: id(200) });
  }
}
/** What a handler has to do: run the next step until there is none. */
const follow = async (_: unknown, { release }: HandlerScope) => {
  for (let step = release!.next; step !== null; step = release!.next) await release!.run(step, step === "upload" ? UPLOAD : undefined);
  return { data: { jobRef: "job-1", targetVersion: "version-1", verificationRef: null } };
};
function setup({ plan = buildReleasePlan(planInput()) as Json, handler = follow as unknown, health = "healthy" as Awaited<ReturnType<HealthPort["verify"]>>, over = {} as Partial<Ports> } = {}) {
  const provider = new Provider();
  const transport = new MockTransport((request) => provider.answer(request));
  const plans = new MemoryPlans();
  plans.plans.set(digest(plan), plan);
  const checks: unknown[] = [];
  const policy = new DemoPolicy({ approve: "D" });
  const ports = demoPorts(transport, {
    policy, plans, handlers: { cf_deploy: handler } as ToolHandlers, health: { verify: async (_, about) => { checks.push(about); return health; } }, ...over,
  });
  const connector = createConnector({ clock: new ManualClock(20_000), enabledOperations: ["workers.versions.create", "workers.deployments.create"] });
  const context = demoContext({ capabilities: ["R", "D"] });
  const input = { ...common(), planDigest: digest(plan), bundleDigest: ARTIFACT, approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef" };
  const run = (more: object = {}) => connector.invoke(context, { tool: "cf_deploy", input: { ...input, ...more } }, ports);
  const changes = () => transport.requests.filter((request) => request.method !== "GET");
  const evidence = () => (ports.journal as MemoryJournal).records.at(-1)?.release;
  return { provider, transport, policy, checks, run, changes, evidence };
}

test("an approved release uploads, deploys, reads back and checks its health", async () => {
  const { run, changes, evidence, provider, policy, checks } = setup();
  const result = await run();
  assert.equal(reason(result), "ok");
  assert.deepEqual(changes().map((request) => request.operationId), ["workers.versions.create", "workers.deployments.create"]);
  assert.equal(new URL(changes()[0]!.url).search, "?bindings_inherit=strict");
  assert.deepEqual(provider.deployments.at(-1), [{ version_id: NEW, percentage: 100 }]);
  assert.deepEqual([evidence()?.outcome, evidence()?.receipts.map((each) => `${each.step} ${each.status}`)], ["released", ["upload done", "deploy_1 done", "readback_1 done", "health_1 done"]]);
  assert.equal(evidence()?.data_restored, false);
  // Policy hears the step, the exact request and the state in which it starts.
  assert.deepEqual(policy.changes.map((change) => change.step?.id), ["upload", "deploy_1"]);
  assert.ok(policy.changes.every((change) => change.observedDigest === change.step?.expectedStateDigest));
  assert.deepEqual((checks[0] as { version: string }).version, versionRefOf(target, NEW));
  assert.ok(![OLD, NEW].some((each) => JSON.stringify([result, evidence()]).includes(each)));
});

test("an unhealthy version is replaced by the one before it", async () => {
  for (const health of ["unhealthy", "unknown"] as const) {
    const { run, evidence, provider } = setup({ health });
    const result = await run();
    assert.ok(result.status === "partial");
    assert.deepEqual(result.coverage.gaps, ["rolled_back"]);
    assert.deepEqual(provider.deployments.at(-1), [{ version_id: OLD, percentage: 100 }]);
    assert.deepEqual([evidence()?.outcome, evidence()?.receipts.at(-1)?.step], ["rolled_back", "rollback_readback"]);
  }
});

test("without a proven way back an unhealthy release stops and says so", async () => {
  const { run, evidence, changes } = setup({ plan: buildReleasePlan(planInput({ compatibilityDigest: null })), health: "unhealthy" });
  const result = await run();
  assert.ok(result.status === "partial");
  assert.deepEqual([result.coverage.gaps, evidence()?.outcome, changes().length], [["release_incomplete"], "stopped", 2]);
});

test("each deployment of a gradual release starts from the state before it", async (t) => {
  const plan = buildReleasePlan(planInput({ percents: [10, 50, 100] }));
  await t.test("to the end", async () => {
    const { run, provider, evidence } = setup({ plan });
    assert.equal(reason(await run()), "ok");
    assert.deepEqual(provider.deployments.map((versions) => versions[0]!.percentage), [100, 10, 50, 100]);
    assert.equal(evidence()?.receipts.length, 10);
  });
  await t.test("back from the middle", async () => {
    let asked = 0;
    const health: HealthPort = { verify: async () => ((asked += 1) === 2 ? "unhealthy" : "healthy") };
    const { run, provider, evidence } = setup({ plan, over: { health } });
    await run();
    assert.deepEqual(provider.deployments.at(-1), [{ version_id: OLD, percentage: 100 }]);
    assert.equal(evidence()?.outcome, "rolled_back");
  });
});

test("a state that nobody approved stops the release before its next change", async (t) => {
  await t.test("before the upload", async () => {
    const { run, provider, changes, evidence } = setup();
    provider.deployments.push([{ version_id: OTHER, percentage: 100 }]);
    assert.equal(reason(await run()), "source_changed");
    assert.deepEqual([changes().length, evidence()?.outcome], [0, "not_changed"]);
  });
  await t.test("a newer upload that does not serve, from which bindings would be taken", async () => {
    const { run, provider, changes } = setup();
    provider.versions.push(OTHER);
    assert.equal(reason(await run()), "source_changed");
    assert.equal(changes().length, 0);
  });
  await t.test("between upload and deployment", async () => {
    const { run, provider, changes, evidence } = setup();
    provider.fault = (request, apply) => {
      const answer = apply();
      if (request.operationId === "workers.versions.create") provider.deployments.push([{ version_id: OTHER, percentage: 100 }]);
      return answer;
    };
    assert.equal(reason(await run()), "mutation_outcome_unknown", "the upload did happen");
    assert.deepEqual([changes().length, evidence()?.outcome, evidence()?.receipts.map((each) => each.status)], [1, "stopped", ["done", "refused"]]);
  });
  await t.test("policy says no to one step", async () => {
    const { run, policy, changes } = setup();
    policy.beforeChange = async (_, __, change) => change.step?.id !== "deploy_1";
    await run();
    assert.equal(changes().length, 1);
  });
  await t.test("readback shows something else", async () => {
    const { run, provider, changes, evidence } = setup();
    provider.fault = (request, apply) => {
      const answer = apply();
      if (request.operationId === "workers.deployments.create" && provider.deployments.length === 2) provider.deployments.push([{ version_id: OTHER, percentage: 100 }]);
      return answer;
    };
    await run();
    // Somebody else deployed. Undoing our release would undo theirs.
    assert.deepEqual([changes().length, evidence()?.outcome], [2, "stopped"]);
  });
});

test("after a deployment without a clear answer nothing more is sent", async () => {
  for (const lost of ["hang", new Error("ECONNRESET"), respond(502, ""), respond(200, "{")] as const) {
    const { run, provider, changes, evidence } = setup();
    provider.fault = (request, apply) => (request.operationId === "workers.deployments.create" ? (apply(), lost) : apply());
    assert.equal(reason(await run()), "mutation_outcome_unknown");
    assert.deepEqual([changes().length, evidence()?.outcome, evidence()?.receipts.at(-1)?.status], [2, "unknown", "unknown"]);
    assert.equal(reason(await run()), "mutation_outcome_unknown");
    assert.equal(changes().length, 2);
  }
});

test("an accepted upload that names no new version stays open", async () => {
  for (const answer of [{}, { id: OLD }, { id: "x" }, null] as Json[]) {
    const { run, provider, changes, evidence } = setup();
    provider.fault = (request, apply) => (request.operationId === "workers.versions.create" ? ok(answer) : apply());
    assert.equal(reason(await run()), "mutation_outcome_unknown");
    assert.deepEqual([changes().length, evidence()?.outcome], [1, "unknown"]);
  }
});

test("a handler can only run the next step, once, with the approved upload", async (t) => {
  const attempts: Readonly<Record<string, (scope: HandlerScope) => Promise<unknown>>> = {
    "skip the upload": ({ release }) => release!.run("deploy_1"),
    "start with the rollback": ({ release }) => release!.run("rollback"),
    "an unknown step": ({ release }) => release!.run("delete"),
    "upload without a body": ({ release }) => release!.run("upload"),
    "another body": ({ release }) => release!.run("upload", { ...(UPLOAD as object), files: [] }),
    "a general change": ({ gateway, context }) => gateway.mutate("workers.deployments.create", { target: context.resources.find((r) => r.ref === "ref-a")!, observedDigest: "0".repeat(64), body: {} }),
    "the internal method": ({ gateway }) => (gateway as unknown as { change: () => Promise<unknown> }).change(),
  };
  for (const [name, attempt] of Object.entries(attempts)) {
    await t.test(name, async () => {
      const { run, changes } = setup({ handler: async (_: unknown, scope: HandlerScope) => { await attempt(scope); return follow(_, scope); } });
      assert.equal((await run()).status, "error");
      assert.equal(changes().length, 0);
    });
  }
  await t.test("two steps at once", async () => {
    const { run, changes } = setup({ handler: async (_: unknown, { release }: HandlerScope) => { await Promise.all([release!.run("upload", UPLOAD), release!.run("upload", UPLOAD)]); } });
    await run();
    assert.ok(changes().length <= 1);
  });
  await t.test("stopping early is not a success", async () => {
    const { run } = setup({ handler: async (_: unknown, { release }: HandlerScope) => { await release!.run("upload", UPLOAD); return { data: { jobRef: "job-1", targetVersion: "version-1", verificationRef: null } }; } });
    const result = await run();
    assert.ok(result.status === "partial" && result.coverage.gaps.includes("release_incomplete"));
  });
});

test("a plan that does not fit the call is refused before anything is sent", async (t) => {
  const good = buildReleasePlan(planInput());
  const plans: Readonly<Record<string, readonly [Json, string, object?]>> = {
    "another project": [buildReleasePlan(planInput({ project: "demo-other" })), "profile_mismatch"],
    "another Worker": [buildReleasePlan(planInput({ target: { ...target, nativeId: "worker-b" } })), "resource_not_assigned"],
    "another bundle": [good, "approval_mismatch", { bundleDigest: "3".repeat(64) }],
    expired: [buildReleasePlan(planInput({ createdAt: "2025-01-01T00:00:00Z", expiresAt: "2025-01-01T01:00:00Z" })), "plan_changed"],
    production: [{ ...good, environment: "prod" } as Json, "plan_changed"],
    "steps in another order": [{ ...good, steps: [good.steps[1]!, good.steps[0]!, ...good.steps.slice(2)] } as Json, "plan_changed"],
    "no health check": [{ ...good, steps: good.steps.filter((step) => step.action !== "verify_health") } as Json, "plan_changed"],
    "a deletion as a step": [{ ...good, steps: [{ id: "x", action: "delete", operation: "workers.scripts.delete" }, ...good.steps] } as unknown as Json, "plan_changed"],
    "a later version": [{ ...good, contract: "gefi.cloudflare.plan.v3" } as Json, "unsupported_version"],
    "a rollback to something else": [{ ...good, steps: good.steps.map((step) => (step.action === "rollback_version" ? { ...step, result_state_digest: "9".repeat(64) } : step)) } as Json, "plan_changed"],
    "traffic that differs from its digest": [{ ...good, steps: good.steps.map((step) => (step.action === "deploy_version" ? { ...step, percent: 50 } : step)) } as Json, "plan_changed"],
  };
  for (const [name, [plan, expected, more]] of Object.entries(plans)) {
    await t.test(name, async () => {
      const { run, transport } = setup({ plan });
      assert.equal(reason(await run(more)), expected);
      assert.equal(transport.requests.length, 0);
    });
  }
  await t.test("no health port", async () => {
    const { run, transport } = setup({ over: { health: undefined } as unknown as Partial<Ports> });
    assert.equal(reason(await run()), "dependency_missing");
    assert.equal(transport.requests.length, 0);
  });
});

test("a plan is a pure result of its input, and version 1 has no steps", () => {
  const plan = buildReleasePlan(planInput());
  assert.equal(digest(plan), digest(buildReleasePlan(planInput())));
  assert.deepEqual(ReleasePlan.parse(plan), plan);
  assert.throws(() => buildReleasePlan(planInput({ percents: [10] })));
  assert.throws(() => buildReleasePlan(planInput({ percents: [50, 50, 100] })), "a step that changes nothing");
  const { steps: _steps, base_version: _base, ...first } = plan;
  assert.equal(releasePlanOf({ ...first, contract: "gefi.cloudflare.plan.v1" }), null);
  assert.throws(() => releasePlanOf({ ...first, contract: "gefi.cloudflare.plan.v1", steps: [] }));
  assert.equal(releasePlanOf({ contract: "demo.plan" }), null);
  assert.notEqual(servingDigest("w", [{ version: plannedVersion(ARTIFACT), percent: 100 }]), plan.base_state_digest);
});
