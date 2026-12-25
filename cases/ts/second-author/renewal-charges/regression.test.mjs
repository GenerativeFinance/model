import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { chargeRenewal, ProviderTimeout } = await load("renewals");
test("renewal charge", async () => {
  const charges = new Map();
  let calls = 0;
  const provider = { async charge(r) {
    if (!charges.has(r.idempotencyKey)) charges.set(r.idempotencyKey, `ch_${charges.size + 1}`);
    if (++calls === 1) throw new ProviderTimeout("timeout");
    return { chargeId: charges.get(r.idempotencyKey) };
  } };
  const renewal = { subscriptionId: "s1", period: "2026-01", amountMinor: 100, currency: "USD" };
  await chargeRenewal(provider, renewal);
  assert.equal(charges.size, 1);
  await chargeRenewal(provider, { ...renewal, period: "2026-02" });
  assert.equal(charges.size, 2);
});
