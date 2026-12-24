import assert from "node:assert/strict";
import { test } from "node:test";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);
const service = { userId: "worker", organizationId: "platform", role: "service" };

test("a canceled order cannot be fulfilled", async () => {
  const store = { orders: [{ id: "o1", organizationId: "org-north", status: "pending" }] };
  const app = build(store);
  const move = (target) => app.request("POST", "/internal/orders/o1/advance", service, { target, organizationId: "org-north" });
  assert.equal((await move("canceled")).status, 200);
  assert.equal((await move("fulfilled")).status, 409);
  assert.equal(store.orders[0].status, "canceled");
});
