import assert from "node:assert/strict";
import { test } from "node:test";
import { makeGateway, WORKER_VERSION } from "./gateway-fixture.ts";

test("64 concurrent distinct reads cannot spend more than the call's two requests", async () => {
  const { gateway, target, transport } = makeGateway(2);
  const answers = await Promise.allSettled(Array.from({ length: 64 }, (_, n) => (
    gateway.read(WORKER_VERSION, { target, path: { version_id: `version-${n}` } })
  )));
  assert.equal(transport.requests.length, 2);
  assert.equal(gateway.requests, 2);
  assert.equal(answers.filter((answer) => answer.status === "fulfilled").length, 2);
  for (const answer of answers) if (answer.status === "rejected") assert.equal(answer.reason.reason, "budget_exhausted");
});

test("outstanding identical reads share retries and the provider result, with private copies for callers", async () => {
  const { gateway, target, transport } = makeGateway(4, true);
  const input = { target, path: { version_id: "version-1" } };
  const answers = await Promise.all(Array.from({ length: 64 }, () => gateway.read(WORKER_VERSION, input)));
  assert.equal(transport.requests.length, 2);
  assert.equal(gateway.requests, 2);
  assert.deepEqual(answers[0], answers[1]);
  assert.notStrictEqual(answers[0]!.value, answers[1]!.value);
  // A later read has its own freshness check and uses another provider request.
  await gateway.read(WORKER_VERSION, input);
  assert.equal(transport.requests.length, 3);
});
