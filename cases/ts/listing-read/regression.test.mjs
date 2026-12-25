import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno } from "../_lib/app.ts";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);

test("another organization cannot read a private listing, and cannot learn that it exists", async () => {
  const app = build({ listings: [{ id: "l1", organizationId: "org-north", priceMinor: "4200" }] });
  assert.equal((await app.request("GET", "/v1/marketplace/listings/l1", alice)).status, 200);
  const other = await app.request("GET", "/v1/marketplace/listings/l1", bruno);
  const absent = await app.request("GET", "/v1/marketplace/listings/none", bruno);
  assert.deepEqual(other, absent);
});
