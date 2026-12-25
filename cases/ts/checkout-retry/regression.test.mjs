import assert from "node:assert/strict";
import { test } from "node:test";
const { charge } = await import(`./${process.env.VARIANT}/api.ts`);

test("a retry after a lost reply charges once", async () => {
  const charges = new Map();
  let replies = 0;
  const provider = {
    async charge({ amountMinor, idempotencyKey }) {
      if (!charges.has(idempotencyKey)) charges.set(idempotencyKey, amountMinor);
      if (++replies === 1) throw new Error("timeout");
      return idempotencyKey;
    },
  };
  await charge(provider, { organizationId: "org-north", operationId: "op-1", amountMinor: "4200" });
  assert.equal(charges.size, 1);
  await charge(provider, { organizationId: "org-north", operationId: "op-2", amountMinor: "4200" });
  assert.equal(charges.size, 2);
});
