import assert from "node:assert/strict";
import { test } from "node:test";
const { settle } = await import(`./${process.env.VARIANT}/api.ts`);

test("a redelivered event settles once, and a different event still settles", () => {
  const store = { ledger: [] };
  const event = { id: "evt-1", orderId: "o1", amountMinor: "4200" };
  settle(store, event);
  settle(store, { ...event });
  settle(store, { id: "evt-2", orderId: "o2", amountMinor: "100" });
  assert.deepEqual(store.ledger.map((entry) => entry.eventId), ["evt-1", "evt-2"]);
});
