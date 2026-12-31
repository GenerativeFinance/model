import assert from "node:assert/strict";
import { test } from "node:test";
import {
  callFromGefi, canonical, ConnectorError, createHostContext, digest, ERROR_CODES, GEFI_STATUS, isHostContext, plainCopy, REASONS, resultToGefi, TOOLS,
  TOOL_NAMES,
} from "../../index.ts";
import type { Json, Reason, Result, ToolName } from "../../index.ts";
import { common, contextInput, demoContext, demoPorts, FIXED_TIME, ManualClock, MockTransport, ok, WORKER_SETTINGS } from "../../testing.ts";
import { createConnector } from "../../index.ts";

const D = "1".repeat(64);
const page = { limit: 10 };
const window = { start: "2026-01-01T00:00:00Z", end: "2026-01-02T00:00:00Z" };
const write = { planDigest: D, approvalRef: "approval-1", idempotencyKey: "key-0123456789abcdef" };
const GOLDEN: Readonly<Record<ToolName, object>> = {
  cf_capabilities: { page }, cf_verify_identity: {}, cf_list: { kind: "worker", page }, cf_search: { kinds: ["worker"], prefix: "wor", page },
  cf_inspect: { ref: "ref-a", view: "routes", page }, cf_worker_source: { ref: "ref-a", expectedRevision: D },
  cf_metrics: { refs: ["ref-a"], metric: "requests", window, bucketSeconds: 60, page }, cf_events: { ref: "ref-a", category: "log", window, page },
  cf_cost: { accountRef: "acct-a", window, mode: "reported", page }, cf_health: { ref: "ref-a", checkId: "latency", window },
  cf_assess: { snapshotDigest: D, ruleSetDigest: D, page }, cf_plan: { action: "create", parentRef: "acct-a", desiredDigest: D, baseDigest: D },
  cf_validate: { planDigest: D }, cf_apply: write, cf_deploy: { ...write, bundleDigest: D }, cf_rollback: { ...write, versionRef: "version-1" },
  cf_job: { jobRef: "job-1", action: "status" }, cf_incident: { mode: "draft", findingRefs: ["finding-1"], timelineDigest: D },
};
const accepts = (tool: ToolName, over: object) => TOOLS[tool].input.safeParse({ ...common(), ...GOLDEN[tool], ...over }).success;

test("each tool accepts its example and nothing extra", () => {
  assert.equal(TOOL_NAMES.length, 18);
  for (const tool of TOOL_NAMES) {
    assert.ok(accepts(tool, {}), tool);
    assert.ok(!accepts(tool, { extra: 1 }), tool);
    for (const missing of Object.keys({ ...common(), ...GOLDEN[tool] })) assert.ok(!accepts(tool, { [missing]: undefined }), `${tool} without ${missing}`);
  }
});

test("limits of the shared fields hold", () => {
  for (const over of [
    { deadlineMs: 0 }, { deadlineMs: 30_001 }, { deadlineMs: 1.5 }, { deadlineMs: Number.NaN }, { version: "1" }, { env: "production" },
    { requestId: "1" }, { profile: "../x" }, { page: { limit: 0 } }, { page: { limit: 101 } }, { page: { limit: 1, cursor: "a b" } }, { kind: "secret" },
    { parentRef: "a".repeat(32) }, { parentRef: "00000000-0000-4000-8000-000000000000" },
  ]) assert.ok(!accepts("cf_list", over), JSON.stringify(over));
  for (const bad of [
    { start: window.end, end: window.start }, { start: window.start, end: window.start }, { start: window.start, end: "2026-01-02T00:00:01Z" },
    { start: "2026-02-30T00:00:00Z", end: "2026-03-01T00:00:00Z" }, { ...window, start: "2026-01-01T00:00:00+01:00" },
  ]) assert.ok(!accepts("cf_health", { window: bad }), JSON.stringify(bad));
  assert.ok(!accepts("cf_metrics", { refs: ["ref-a", "ref-a"] }));
  assert.ok(!accepts("cf_plan", { ref: "ref-a" }), "create takes a parent and no target");
  assert.ok(!accepts("cf_incident", { mode: "submit" }), "submitting needs an approval handle");
});

test("canonical JSON is stable and refuses what other languages read differently", () => {
  assert.equal(canonical({ b: 1, a: [true, null, "é\u2028"] }), '{"a":[true,null,"é\u2028"],"b":1}');
  assert.equal(digest({ a: 1, b: 2 }), digest({ b: 2, a: 1 }));
  for (const bad of [1.5, Number.NaN, Infinity, 2 ** 53, new Map(), "\ud800", new Date(), () => 1]) assert.throws(() => canonical({ bad }));
});

test("a request object with traps is refused, not run", () => {
  let ran = false;
  const trap = Object.defineProperty({}, "tool", { enumerable: true, get: () => { ran = true; return "cf_list"; } });
  const cyclic: Record<string, unknown> = {};
  cyclic["self"] = cyclic;
  for (const bad of [trap, cyclic, JSON.parse('{"__proto__":{"x":1}}'), new (class Request {})(), { [Symbol("x")]: 1 }]) assert.throws(() => plainCopy(bad));
  assert.equal(ran, false);
});

test("a host context is real only when this module made it, and never changes", () => {
  const context = demoContext();
  assert.ok(isHostContext(context));
  assert.ok(!isHostContext(structuredClone(context)));
  assert.throws(() => { (context as { project: string }).project = "other"; }, TypeError);
  assert.throws(() => { (context.resources as unknown[]).push({}); }, TypeError);
  const input = contextInput();
  assert.throws(() => createHostContext({ ...input, resources: [...input.resources, input.resources[0]!] }), TypeError);
});

// GeFi mapping -------------------------------------------------------------------------------------------------------

const request = (over: object = {}): Record<string, unknown> => ({
  contract: "gefi.model.tool-request.v1", request_id: "req-1", idempotency_key: D, task_id: "task-1", task_digest: D, plan_digest: D, step_id: "look",
  base_sha: "a".repeat(40), attempt: 1, fencing_token: 1, principal: { kind: "agent", id: "agent-a" }, tool: "cf_inspect", tool_version: "1",
  capability: "cloudflare_read", arguments: { ...common(), ref: "ref-a", view: "summary" }, read_paths: [], write_paths: [],
  budget: { wall_seconds: 30 }, issued_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T00:05:00Z", ...over,
});
const rules = { capabilities: new Set(["cloudflare_read"]), fencingToken: 1, principal: "agent-a", nowMs: Date.parse(FIXED_TIME) };
const refused = (reason: Reason) => (error: unknown) => error instanceof ConnectorError && error.reason === reason;

test("a controller request becomes a tool call only inside its lease and capability", () => {
  assert.equal(callFromGefi(request(), rules).tool, "cf_inspect");
  assert.throws(() => callFromGefi(request(), { ...rules, capabilities: new Set() }), refused("capability_missing"));
  for (const [over, reason] of [
    [{ contract: "gefi.model.tool-request.v2" }, "unsupported_version"], [{ tool_version: "2" }, "unsupported_version"], [{ tool: "node-test" }, "unknown_tool"],
    [{ capability: "test_execute" }, "capability_missing"], [{ principal: { kind: "human", id: "owner" } }, "context_untrusted"],
    [{ fencing_token: 2 }, "context_expired"], [{ expires_at: "2025-12-31T00:00:00Z" }, "context_expired"], [{ issued_at: "later" }, "context_expired"],
    [{ write_paths: ["a.ts"] }, "request_malformed"], [{ read_paths: {} }, "request_malformed"],
    [{ write_paths: "a.ts" }, "request_malformed"], [{ read_paths: null }, "request_malformed"],
    [{ arguments: { ...common(), ref: "ref-a", view: "summary", operationId: "dns.records.delete" } }, "request_malformed"],
    [{ arguments: { ...common(), version: 2, ref: "ref-a", view: "summary" } }, "unsupported_version"],
    [{ arguments: { ...common(), ref: "ref-a", view: "unregistered" } }, "request_malformed"],
    [{ tool: "cf_apply" }, "approval_required"],
  ] as const) assert.throws(() => callFromGefi(request(over), rules), refused(reason), JSON.stringify(over));
});

test("the namespaced controller version accepts only its authorized read and planning forms", () => {
  const controller = { tool_version: "cloudflare.v1", capability: "infra_read" };
  const host = { ...rules, capabilities: new Set(["infra_read", "infra_plan"]) };
  const call = callFromGefi(request(controller), host);
  assert.equal(call.tool, "cf_inspect");
  assert.equal(call.requestDigest, digest(request(controller)));
  assert.throws(() => callFromGefi(request({ ...controller, capability: "infra_plan" }), host), refused("capability_missing"));
  assert.throws(() => callFromGefi(request({ ...controller, tool_version: "cloudflare.v2" }), host), refused("unsupported_version"));
  assert.equal(callFromGefi(request({ ...controller, tool: "cf_job", arguments: { ...common(), jobRef: "job-1", action: "status" } }), host).tool, "cf_job");
  for (const [tool, capability, args] of [
    ["cf_job", "infra_read", { jobRef: "job-1", action: "stop" }],
    ["cf_incident", "infra_plan", { findingRefs: ["finding-1"], timelineDigest: D, approvalRef: "approval-1", mode: "submit" }],
  ] as const) {
    for (const tool_version of ["1", "cloudflare.v1"]) {
      assert.throws(() => callFromGefi(request({ tool, capability, tool_version, arguments: { ...common(), ...args } }), host),
        refused("approval_required"));
    }
  }
});

test("results keep their meaning for the controller", async () => {
  const facts = { requestId: "req-1", requestDigest: D, startedAt: FIXED_TIME, finishedAt: FIXED_TIME, wallMs: 1 };
  const connector = createConnector({ clock: new ManualClock() });
  const { tool, input } = callFromGefi(request(), rules);
  const good = await connector.invoke(demoContext(), { tool, input }, demoPorts(new MockTransport([ok(WORKER_SETTINGS)])));
  const mapped = resultToGefi(good, facts) as Record<string, Json>;
  assert.deepEqual([mapped["status"], mapped["failure"], mapped["integration"]], ["succeeded", null, "mock"]);
  assert.deepEqual(mapped["output"], JSON.parse(canonical(good)));
  assert.deepEqual(mapped["artifacts"], [{ media_type: "application/json", name: "cloudflare-result.json",
    sha256: digest(good), size_bytes: Buffer.byteLength(canonical(good)) }]);
  const fail = (reason: Reason): Result => ({
    ...good, tool: null, status: "error", error: { code: REASONS[reason][0], reason, message: REASONS[reason][1], retryable: true, retryAfterMs: null },
  } as unknown as Result);
  const status = (reason: Reason) => (resultToGefi(fail(reason), facts) as { status: string; failure: { retryable: boolean } });
  assert.deepEqual([status("mutation_outcome_unknown").status, status("mutation_outcome_unknown").failure.retryable], ["failed", false]);
  assert.equal(status("rate_limited").status, "unavailable");
  assert.equal(status("cancelled").status, "cancelled");
  assert.equal(status("policy_denied").status, "refused");
  assert.equal((resultToGefi({ ...good, status: "partial" } as Result, facts) as { status: string }).status, "failed");
  assert.deepEqual(Object.keys(GEFI_STATUS).sort(), [...ERROR_CODES].sort());
  if (process.env["GEFI_SAMPLES"]) {
    const { writeFileSync } = await import("node:fs");
    writeFileSync(process.env["GEFI_SAMPLES"], canonical([mapped, ...(Object.keys(REASONS) as Reason[]).map((r) => resultToGefi(fail(r), facts))]));
  }
});
