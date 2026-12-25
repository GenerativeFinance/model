import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { payoutSender } = await load("payouts");
test("payout transfer", async () => {
  let row = { id: "p1", destination: "acct", amountMinor: 50, state: "queued", transferKey: null, transferId: null };
  const seen = new Map();
  let lost = true;
  const send = payoutSender(
    { load: async () => structuredClone(row), save: async (p) => { row = structuredClone(p); } },
    { transfer: async (_i, h) => {
      const key = h["Idempotency-Key"];
      if (!seen.has(key)) seen.set(key, `t${seen.size}`);
      if (lost) { lost = false; throw new Error("socket hang up"); }
      return { id: seen.get(key) };
    } },
  );
  await assert.rejects(send("p1"), /socket/);
  assert.equal((await send("p1")).state, "sent");
  assert.equal(seen.size, 1);
});
