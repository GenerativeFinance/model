import assert from "node:assert/strict";
import { test } from "node:test";
const { applyProviderEvent } = await import(`./${process.env.VARIANT}/api.ts`);

test("an older payment event that arrives late does not undo a cancellation", () => {
  const subscription = { state: "active", sequence: 1 };
  applyProviderEvent(subscription, { state: "canceled", sequence: 3 });
  applyProviderEvent(subscription, { state: "active", sequence: 2 });
  assert.deepEqual(subscription, { state: "canceled", sequence: 3 });
});
