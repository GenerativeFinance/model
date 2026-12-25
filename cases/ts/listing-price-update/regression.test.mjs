import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno, vera } from "../_lib/app.ts";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);

test("an administrator of another organization cannot change a price", async () => {
  const store = { listings: [{ id: "l1", organizationId: "org-north", priceMinor: "4200" }] };
  const app = build(store);
  const url = "/v1/marketplace/listings/l1/price";
  assert.equal((await app.request("PUT", url, vera, { priceMinor: "1" })).status, 403);
  assert.equal((await app.request("PUT", url, alice, { priceMinor: "4300" })).status, 200);
  assert.equal((await app.request("PUT", url, bruno, { priceMinor: "1" })).status, 404);
  assert.equal(store.listings[0].priceMinor, "4300");
});
