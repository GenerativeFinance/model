import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { vendorOrders, OrderBook } = await load("orders");
test("delivery", async () => {
  const rows = ["cancelled", "paid"].map((status, i) => ({ id: `o${i}`, vendorOrganizationId: "org-north", status, history: [] }));
  const app = vendorOrders(new OrderBook(rows));
  await app.request("POST", "/vendor/orders/o0/deliver", alice);
  assert.equal(rows[0].status, "cancelled");
  assert.equal((await app.request("POST", "/vendor/orders/o1/deliver", alice)).body.status, "delivered");
});
