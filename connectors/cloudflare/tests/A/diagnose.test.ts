import assert from "node:assert/strict";
import { test } from "node:test";
import { createConnector, diagnose, explain, OPERATIONS, TOOL_NAMES, TOOLS } from "../../index.ts";
import type { Kind, Ports, View } from "../../index.ts";
import { INSPECT, LIST } from "../../registry/tuples.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, MockTransport, ok } from "../../testing.ts";

const ports = () => demoPorts(new MockTransport(() => ok([])));

test("every operation of the register belongs to a tool or has a reason to stay out", () => {
  const used = new Set([...Object.values(LIST), ...Object.values(INSPECT).flatMap((views) => Object.values(views ?? {}))].flatMap((tuple) => tuple.operations));
  assert.equal(TOOL_NAMES.length, 18);
  assert.ok([...used].every((id) => OPERATIONS.has(id)));
  const views = Object.values(INSPECT).reduce((sum, each) => sum + Object.keys(each ?? {}).length, 0);
  assert.equal(views, 39);
});

test("an operation whose permission is not confirmed cannot be used, whatever the host turns on", () => {
  const unknown = [...OPERATIONS.values()].filter((each) => each.state === "unavailable");
  assert.ok(unknown.length > 0);
  const { operations } = diagnose({ enabledOperations: [...OPERATIONS.keys()] }, ports());
  for (const { id } of unknown) assert.deepEqual(operations.filter((each) => each.id === id).map((each) => [each.usable, each.refusal]), [[false, "operation_disabled"]]);
  for (const each of OPERATIONS.values()) if (each.permission === null) assert.notEqual(each.state, "supported", each.id);
});

test("the diagnosis names what is missing", async () => {
  const none = diagnose({}, {});
  assert.equal(none.integration, "none");
  assert.ok(none.tools.every((tool) => !tool.ready && tool.missing.includes("policy")));
  const all = ports();
  const report = diagnose({}, all);
  assert.equal(report.tools.find((tool) => tool.tool === "cf_inspect")!.ready, true);
  for (const name of ["policy", "journal", "redactor", "budget"] as const) {
    const { [name]: _, ...rest } = all;
    assert.deepEqual(diagnose({}, rest).tools.find((tool) => tool.tool === "cf_inspect")!.missing, [name]);
    const result = await createConnector().invoke(demoContext(), { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } }, rest);
    assert.notEqual(result.status, "ok");
  }
  assert.ok(!JSON.stringify(report).includes(ACCOUNT_ID));
});

test("a live transport that is not the configured one serves nothing", () => {
  const live = { ...ports(), transport: { integration: "live", send: () => Promise.reject(new Error("must not run")) } } as Ports;
  const report = diagnose({ enabledOperations: [...OPERATIONS.keys()] }, live);
  assert.ok(report.tools.every((tool) => !tool.ready && tool.refusal === "remote_disabled"));
  assert.ok(report.operations.every((each) => !each.usable || OPERATIONS.get(each.id)!.audience === "wrangler"));
});

test("what the diagnosis says about a read is what the call answers", async (t) => {
  // The gate comes before the transport, so an empty provider is enough to tell a refusal from an attempt.
  const reads = Object.keys(LIST).map((kind) => kind as Kind).filter((kind) => LIST[kind].privilege === "R" && !["dns_record", "worker_route", "zone_ruleset"].includes(kind));
  for (const kind of reads) {
    await t.test(kind, async () => {
      const { operations } = explain({ kind }, {}, ports());
      const parent = ["worker_version", "deployment"].includes(kind) ? { parentRef: "ref-a" } : {};
      const result = await createConnector().invoke(demoContext(), { tool: "cf_list", input: { ...common(), kind, ...parent, page: { limit: 10 } } }, ports());
      const off = result.status === "error" && result.error.reason === "operation_disabled";
      if (operations.every((each) => each.usable)) assert.equal(off, false, JSON.stringify(result));
      if (off) assert.ok(operations.some((each) => each.refusal === "operation_disabled"));
    });
  }
  assert.throws(() => explain({ kind: "queue", view: "schema" as View }, {}, ports()));
  assert.ok(TOOL_NAMES.every((name) => TOOLS[name]));
});
