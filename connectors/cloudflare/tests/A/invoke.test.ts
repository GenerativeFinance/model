import { assertSafe } from "../../transport/guard.ts";
import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector, digest, invoke } from "../../index.ts";
import type { Answer, FailureResult, Ports, Result } from "../../index.ts";
import {
  ACCOUNT_ID, common, DEMO_PLAN, demoContext, demoPorts, DemoPolicy, foreignContext, ManualClock, MemoryBudget, MemoryJournal, MockTransport, ok,
  WORKER_SETTINGS,
} from "../../testing.ts";

const summary = (over: object = {}) => ({ tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary", ...over } });
const setup = (over: Partial<Ports> = {}) => {
  const transport = new MockTransport(() => ok(WORKER_SETTINGS));
  return { transport, ports: demoPorts(transport, over), connector: createConnector({ clock: new ManualClock() }) };
};
const reasonOf = (result: Result): string => (result.status === "error" ? result.error.reason : result.status);

test("summary of ref-a: one request, two audit records, no provider identifier", async () => {
  const { transport, ports, connector } = setup();
  const result = (await connector.invoke(demoContext(), summary(), ports)) as Answer<"cf_inspect">;
  assert.equal(result.status, "ok");
  assert.equal(result.integration, "mock");
  assert.deepEqual(result.data?.fields[0], { name: "compatibilityDate", value: "2025-12-01" });
  assert.equal(transport.requests.length, 1);
  assert.equal(transport.requests[0]?.url, `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT_ID}/workers/scripts/worker-a/settings`);
  assert.deepEqual((ports.journal as MemoryJournal).records.map((r) => [r.phase, r.outcome]), [["decision", "started"], ["outcome", "ok"]]);
  assert.equal(result.auditId, "audit-2");
  assert.deepEqual((ports.budget as MemoryBudget).settled, [1]);
  assert.ok(!JSON.stringify(result).includes(ACCOUNT_ID));
});

test("bindings lead to queue-a", async () => {
  const { ports, connector } = setup();
  const result = (await connector.invoke(demoContext(), summary({ view: "bindings" }), ports)) as Answer<"cf_inspect">;
  assert.deepEqual(result.data?.edges, [{ from: "ref-a", to: "queue-a", relation: "produces_to" }]);
});

test("every refusal makes zero provider requests", async (t) => {
  const deploy = {
    tool: "cf_deploy",
    input: { ...common(), planDigest: digest(DEMO_PLAN), bundleDigest: "2".repeat(64), approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef" },
  };
  const changer = demoContext({ capabilities: ["R", "D", "H"] });
  const handler = { cf_deploy: async () => assert.fail("the handler must not run") };
  const revoked = new DemoPolicy();
  revoked.revoked = true;
  const cases: readonly [string, unknown, unknown, Partial<Ports>, string][] = [
    ["foreign ref", demoContext(), summary({ ref: "ref-b" }), {}, "resource_not_assigned"],
    ["same name in another project", foreignContext(), summary(), {}, "resource_not_assigned"],
    ["unknown ref", demoContext(), summary({ ref: "ref-z" }), {}, "resource_not_assigned"],
    ["provider identifier as ref", demoContext(), summary({ ref: ACCOUNT_ID }), {}, "request_malformed"],
    ["revoked authorization", demoContext(), summary(), { policy: revoked }, "scope_revoked"],
    ["profile that is not assigned", demoContext(), summary({ profile: "demo-prod" }), {}, "profile_mismatch"],
    ["environment that is not assigned", demoContext(), summary({ env: "prod" }), {}, "profile_mismatch"],
    ["context from JSON", JSON.parse(JSON.stringify(demoContext())), summary(), {}, "context_untrusted"],
    ["copied context", { ...demoContext() }, summary(), {}, "context_untrusted"],
    ["context inside the request", demoContext(), { ...summary(), context: { project: "demo-gefi" } }, {}, "request_malformed"],
    ["approval decision inside the request", demoContext(), summary({ approved: true }), {}, "request_malformed"],
    ["credential inside the request", demoContext(), summary({ apiToken: "x" }), {}, "request_malformed"],
    ["approval written by a model", changer, deploy, { handlers: handler }, "approval_required"],
    ["missing capability", demoContext({ capabilities: ["P"] }), summary(), {}, "capability_missing"],
    ["expired lease", demoContext({ lease: { id: "lease-1", fencingToken: 1, expiresAtMs: 0 } }), summary(), {}, "context_expired"],
    ["empty budget", demoContext(), summary(), { budget: new MemoryBudget(0) }, "budget_exhausted"],
    ["unknown tool", demoContext(), { tool: "cf_shell", input: common() }, {}, "unknown_tool"],
    ["newer version", demoContext(), summary({ version: 2 }), {}, "unsupported_version"],
    ["combination that does not exist", demoContext(), summary({ ref: "queue-a", view: "bindings" }), {}, "unsupported_operation"],
    ["live transport", demoContext(), summary(), { transport: { integration: "live", send: () => assert.fail("sent") } }, "remote_disabled"],
  ];
  for (const [name, context, request, over, expected] of cases) {
    await t.test(name, async () => {
      const { transport, ports, connector } = setup(over);
      const result = await connector.invoke(context as never, request, ports);
      assert.equal(reasonOf(result), expected);
      assert.equal(transport.requests.length, 0);
      assert.equal(result.costUnits, 0);
      assert.equal((ports.journal as MemoryJournal).records.at(-1)?.reason, expected);
    });
  }
});

test("a foreign and an unknown handle cannot be told apart", async () => {
  const { ports, connector } = setup();
  const [foreign, unknown] = await Promise.all(["ref-b", "ref-z"].map((ref) => connector.invoke(demoContext(), summary({ ref }), ports)));
  assert.deepEqual({ ...foreign, auditId: null }, { ...unknown, auditId: null });
});

test("without ports the default connector refuses", async () => {
  const result = (await invoke(
    demoContext({ lease: { id: "lease-1", fencingToken: 1, expiresAtMs: Number.MAX_SAFE_INTEGER } }), summary(),
  )) as FailureResult;
  assert.equal(result.error.reason, "dependency_missing");
});

test("each missing port refuses before the provider is reached", async (t) => {
  for (const port of ["policy", "journal", "redactor", "budget", "credentials", "transport"] as const) {
    await t.test(port, async () => {
      const { transport, ports, connector } = setup();
      const { [port]: _, ...rest } = ports;
      assert.equal(reasonOf(await connector.invoke(demoContext(), summary(), rest as Ports)), "dependency_missing");
      assert.equal(transport.requests.length, 0);
    });
  }
});

test("no data is returned when the outcome cannot be recorded", async () => {
  let calls = 0;
  const journal = { append: async () => { if ((calls += 1) > 1) throw new Error("disk full"); return { auditId: "audit-1" }; } };
  const { ports, connector, transport } = setup({ journal });
  const result = await connector.invoke(demoContext(), summary(), ports);
  assert.equal(reasonOf(result), "audit_failed");
  assert.equal(transport.requests.length, 1);
});

test("nothing is requested when the decision cannot be recorded", async () => {
  const { ports, connector, transport } = setup({ journal: { append: async () => { throw new Error("disk full"); } } });
  assert.equal(reasonOf(await connector.invoke(demoContext(), summary(), ports)), "audit_failed");
  assert.equal(transport.requests.length, 0);
});

test("a policy cannot add an operation or keep an old revision", async () => {
  const base = new DemoPolicy();
  for (const [over, expected] of [
    [{ operations: ["dns.records.delete"] }, "dependency_failed"],
    [{ policyRevision: "policy-0" }, "scope_revoked"],
    [{ expiresAtMs: 0 }, "scope_revoked"],
  ] as const) {
    const policy = { isCurrent: base.isCurrent, authorize: async (...args: Parameters<DemoPolicy["authorize"]>) => ({ ...(await base.authorize(...args)), ...over }) };
    const { ports, connector, transport } = setup({ policy: policy as never });
    assert.equal(reasonOf(await connector.invoke(demoContext(), summary(), ports)), expected);
    assert.equal(transport.requests.length, 0);
  }
});

test("results that carry a secret or a provider identifier are withheld", async () => {
  for (const value of ["Bearer abcdefghijklmnopqrstuvwxyz", ACCOUNT_ID, `id ${"e".repeat(32)}`]) {
    const { ports, connector } = setup();
    ports.transport = new MockTransport(() => ok({ ...(WORKER_SETTINGS as object), usage_model: value }));
    const result = await connector.invoke(demoContext(), summary(), ports);
    assert.equal(reasonOf(result), "output_unsafe");
    assert.ok(!JSON.stringify(result).includes(value));
  }
});

test("the output guard detects known identifiers embedded inside longer hexadecimal strings", () => {
  const base = demoContext();
  const nativeId = "00000000-0000-4000-8000-00000000abcd";
  const combined = "prefix-00000000-0000-4000-8000-00000000ef00";
  const trailing = `${"b".repeat(32)}\n`;
  const context = demoContext({
    resources: [...base.resources,
      { ...base.resources[4]!, ref: "db-embedded", nativeId },
      { ...base.resources[4]!, ref: "db-compound", nativeId: combined },
      { ...base.resources[4]!, ref: "db-trailing", nativeId: trailing }],
  });
  for (const value of [`f${ACCOUNT_ID}0`, `a${nativeId}b`, `${combined}b`, `a${trailing}`]) {
    assert.throws(() => assertSafe({ [value]: "label" }, context), { reason: "output_unsafe" });
  }
  const neutral = "e".repeat(64);
  assert.doesNotThrow(() => assertSafe({ [neutral]: neutral }, context));
});
