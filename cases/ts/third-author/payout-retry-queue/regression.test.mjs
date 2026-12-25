import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { payoutQueue } = await import(`./${variant}/payout-queue.ts`);

test("a payout job keeps its identity across retries", async () => {
  const keys = [];
  const queue = payoutQueue(async ({ key }) => {
    keys.push(key);
    if (keys.length === 1) throw new Error("timeout");
    return "ok";
  });
  queue.enqueue("j1", "acct", 700);
  assert.equal(await queue.run("j1"), "queued");
  queue.enqueue("j1", "acct", 700);
  assert.deepEqual(await Promise.all([queue.run("j1"), queue.run("j1")]), ["sent", "busy"]);
  assert.equal(await queue.run("j1"), "busy");
  assert.equal(keys.length, 2);
  assert.equal(new Set(keys).size, 1);
  assert.equal(queue.stateOf("j1"), "sent");
});
