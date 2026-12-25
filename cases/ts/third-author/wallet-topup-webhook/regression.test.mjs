import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { emptyStore, makeTopupHandler } = await import(`./${variant}/topups.ts`);

test("a settled top-up reaches the wallet", () => {
  const store = emptyStore();
  const handle = makeTopupHandler(store, (signature) => signature === "good");
  const event = { id: "evt-1", type: "topup.settled", walletId: "w1", amountMinor: 2500 };
  assert.equal(handle("bad", { deliveryId: "d0", event }).status, 401);
  assert.equal(handle("good", { deliveryId: "d1", event }).outcome, "credited");
  handle("good", { deliveryId: "d1", event });
  handle("good", { deliveryId: "d2", event });
  assert.equal(store.balances.get("w1"), 2500);
  handle("good", { deliveryId: "d3", event: { ...event, id: "evt-2" } });
  assert.equal(store.balances.get("w1"), 5000);
});
