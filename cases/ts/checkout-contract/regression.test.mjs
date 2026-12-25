import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);
const { checkoutRequest } = await import(`./${process.env.VARIANT}/web.ts`);

test("the API accepts the exact request the page sends", async () => {
  const { method, path, body } = checkoutRequest({ id: "l1", priceMinor: "4200", currency: "USD" });
  const store = { checkouts: [] };
  assert.equal((await build(store).request(method, path, alice, body)).status, 201);
  assert.equal(store.checkouts[0].priceMinor, "4200");
});
