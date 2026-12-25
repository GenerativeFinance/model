import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { CanaryConfig, OPERATIONS } from "../../index.ts";
import { canary, offline } from "../../architecture/example.ts";
import template from "../../architecture/canary.template.json" with { type: "json" };
import { snapshot } from "../../registry/registry.ts";
import { UNREGISTERED } from "../../registry/unregistered.ts";
import { common, demoContext, demoPorts, ManualClock, MockTransport, ok, WORKER_SETTINGS } from "../../testing.ts";

test("the example in the SDK guide works offline, and its canary is off with the template", async (t) => {
  const transport = new MockTransport(() => ok(WORKER_SETTINGS));
  // The example uses the system clock, and the fixture is valid only around its own date.
  mock.timers.enable({ apis: ["Date"], now: new ManualClock().now() });
  t.after(() => mock.timers.reset());
  const host = { context: demoContext(), ports: demoPorts(transport) };
  const result = await offline(host, "ref-a");
  assert.equal(result.status, "ok", JSON.stringify(result));
  let sent = 0;
  const { read, evidence } = canary(host, CanaryConfig.parse(template), { integration: "mock", fetch: async () => { sent += 1; throw new Error("not expected"); } });
  const refused = await read("cf_inspect", { ...common(), ref: "ref-a", view: "summary" });
  assert.ok(refused.status === "error" && refused.error.reason === "remote_disabled");
  assert.deepEqual([sent, evidence().requests.length], [0, 0]);
});

test("an operation that is listed as not registered really is not", () => {
  const registered = new Set([...OPERATIONS.values()].map((each) => `${each.method} ${each.path}`));
  assert.ok(UNREGISTERED.every((each) => !registered.has(each.request)));
  assert.equal(snapshot.operations.filter((each) => each.availability === "deprecated").length, 8);
});
