import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { createSubscriptionMirror } = await load("subscription-sync");
test("subscription mirror", () => {
  const mirror = createSubscriptionMirror();
  const e = (sequence, status) => ({ subscriptionId: "s", sequence, status, seats: 3 });
  mirror.receive(e(1, "active"));
  assert.equal(mirror.activeSeats(), 3);
  mirror.receive(e(3, "canceled"));
  mirror.receive(e(2, "active"));
  assert.equal(mirror.get("s").status, "canceled");
});
