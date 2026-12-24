import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector } from "../../index.ts";
import type { Answer, FailureResult, HandlerScope, Ports, Result, ToolHandlers } from "../../index.ts";
import {
  common, demoContext, demoPorts, DemoPolicy, ManualClock, MemoryJournal, MemoryReplay, MockTransport, ok, respond,
} from "../../testing.ts";

const deploy = (over: object = {}) => ({
  tool: "cf_deploy",
  input: { ...common(), planDigest: "1".repeat(64), bundleDigest: "2".repeat(64), approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef", ...over },
});
const release = async (_: unknown, { context, gateway }: HandlerScope) => {
  const target = context.resources.find((r) => r.ref === "ref-a")!;
  await gateway.mutate("workers.deployments.create", { target, body: { strategy: "percentage", versions: [] } });
  return { data: { jobRef: "job-1", targetVersion: "version-1", verificationRef: null } };
};
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);
function setup(reply: ConstructorParameters<typeof MockTransport>[0], over: Partial<Ports> = {}, enabled = ["workers.deployments.create"]) {
  const transport = new MockTransport(reply);
  const ports = demoPorts(transport, { policy: new DemoPolicy({ approve: "D" }), handlers: { cf_deploy: release } as ToolHandlers, ...over });
  const connector = createConnector({ clock: new ManualClock(20_000), enabledOperations: enabled });
  const context = demoContext({ capabilities: ["R", "D"] });
  return { transport, ports, run: (request: unknown) => connector.invoke(context, request, ports) };
}
const done = () => ok({ id: "deployment" });

test("an approved change is sent once, and a replay returns the stored answer", async () => {
  const { run, transport, ports } = setup(done);
  const first = (await run(deploy())) as Answer<"cf_deploy">;
  assert.equal(first.status, "ok");
  const again = (await run(deploy({ requestId: "00000000-0000-4000-8000-000000000002" }))) as Answer<"cf_deploy">;
  assert.deepEqual(again.data, first.data);
  assert.deepEqual([again.requestId, again.costUnits], ["00000000-0000-4000-8000-000000000002", 0]);
  assert.equal(transport.requests.length, 1);
  assert.equal((ports.journal as MemoryJournal).records[0]?.approvalRef, "approval-1");
});

test("the same key for another change is a conflict", async () => {
  const { run, transport } = setup(done);
  await run(deploy());
  assert.equal(reason(await run(deploy({ bundleDigest: "3".repeat(64) }))), "idempotency_conflict");
  assert.equal(transport.requests.length, 1);
});

test("fifty calls at once with one key send one request", async () => {
  const { run, transport } = setup(done);
  const results = await Promise.all(Array.from({ length: 50 }, () => run(deploy())));
  assert.equal(transport.requests.length, 1);
  assert.equal(results.filter((r) => r.status === "ok").length, 1);
  assert.ok(results.every((r) => ["ok", "in_progress"].includes(reason(r))));
});

test("a change with an unclear outcome is never sent again", async (t) => {
  const cases = {
    timeout: "hang", reset: new Error("ECONNRESET"), "server error": respond(502, ""), "cut answer": respond(200, '{"succ'),
    "HTTP 200 with a failure": respond(200, '{"success":false,"errors":[{"code":1}],"result":null}'), "too large": respond(200, "", { "content-length": "99999999" }),
    redirect: respond(307, ""),
  } as const;
  for (const [name, reply] of Object.entries(cases)) {
    await t.test(name, async () => {
      const { run, transport } = setup([reply]);
      const first = (await run(deploy())) as FailureResult;
      assert.deepEqual([first.error.code, first.error.retryable], ["unknown_effect", false]);
      assert.equal(reason(await run(deploy())), "mutation_outcome_unknown");
      assert.equal(transport.requests.length, 1);
    });
  }
});

test("a change that was clearly refused is not retried, and its key is free again", async () => {
  const { run, transport } = setup([respond(409, ""), done()]);
  assert.equal(reason(await run(deploy())), "provider_conflict");
  assert.equal(transport.requests.length, 1);
  assert.equal((await run(deploy())).status, "ok");
});

test("a later refusal does not hide that an earlier step went through", async () => {
  const two = async (_: unknown, scope: HandlerScope) => {
    await release(null, scope);
    const target = scope.context.resources.find((r) => r.ref === "ref-a")!;
    await scope.gateway.mutate("workers.versions.create", { target, body: { metadata: { main_module: "a.js" } } });
    return assert.fail();
  };
  const { run } = setup([done(), respond(403, "")], { handlers: { cf_deploy: two } as ToolHandlers }, ["workers.deployments.create", "workers.versions.create"]);
  assert.equal(reason(await run(deploy())), "mutation_outcome_unknown");
});

test("a handler that fails after its change reports an unknown effect", async () => {
  const broken = async (_: unknown, scope: HandlerScope) => { await release(null, scope); throw new Error("bug"); };
  const { run, ports } = setup(done, { handlers: { cf_deploy: broken } as ToolHandlers });
  assert.equal(reason(await run(deploy())), "mutation_outcome_unknown");
  assert.equal((ports.journal as MemoryJournal).records.at(-1)?.outcome, "unknown_effect");
});

test("a lost outcome record after a change is an unknown effect, and the key still answers", async () => {
  let calls = 0;
  const journal = { append: async () => { if ((calls += 1) === 2 || calls === 3) throw new Error("disk full"); return { auditId: `audit-${calls}` }; } };
  const { run, transport } = setup(done, { journal });
  assert.equal(reason(await run(deploy())), "mutation_outcome_unknown");
  assert.equal((await run(deploy())).status, "ok");
  assert.equal(transport.requests.length, 1);
});

test("approvals cover one exact change", async (t) => {
  const good = new DemoPolicy({ approve: "D" });
  const changed = (over: object) => ({
    isCurrent: good.isCurrent,
    authorize: async (...args: Parameters<DemoPolicy["authorize"]>) => {
      const decision = await good.authorize(...args);
      return decision.decision === "allow" ? { ...decision, approval: { ...decision.approval!, ...over } } : decision;
    },
  });
  const cases: readonly [string, object][] = [
    ["other reference", { ref: "approval-2" }], ["own approval", { approver: "agent-a" }], ["expired", { expiresAtMs: 0 }],
    ["other cost", { maxCostUnits: 1 }], ["other nonce", { nonce: "nonce-another-0123456" }], ["other subject", { subjectDigest: "0".repeat(64) }],
    ["weaker privilege", { privilege: "S" }],
  ];
  for (const [name, over] of cases) {
    await t.test(name, async () => {
      const { run, transport } = setup(done, { policy: changed(over) });
      assert.equal(reason(await run(deploy())), "approval_mismatch");
      assert.equal(transport.requests.length, 0);
    });
  }
  await t.test("off by default", async () => {
    const { run, transport } = setup(done, {}, []);
    assert.equal(reason(await run(deploy())), "operation_disabled");
    assert.equal(transport.requests.length, 0);
  });
  await t.test("no replay ledger", async () => {
    const { ports, transport } = setup(done);
    const { replay: _, ...rest } = ports as { replay: MemoryReplay } & Ports;
    const result = await createConnector({ clock: new ManualClock(1) }).invoke(demoContext({ capabilities: ["D"] }), deploy(), rest);
    assert.equal(reason(result), "dependency_missing");
    assert.equal(transport.requests.length, 0);
  });
});
