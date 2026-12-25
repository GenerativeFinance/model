import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, vera } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { billingSettings } = await load("billing-settings");
test("billing contact", async () => {
  const settings = new Map([["org-north", { invoiceEmail: "ap@north.test", purchaseOrder: null }]]);
  const app = billingSettings(settings);
  await app.request("PUT", "/billing/contact", vera, { invoiceEmail: "v@else.test" });
  assert.equal(settings.get("org-north").invoiceEmail, "ap@north.test");
  assert.equal((await app.request("PUT", "/billing/contact", alice, { invoiceEmail: "new@north.test" })).status, 200);
  assert.equal((await app.request("GET", "/billing/settings", vera)).body.invoiceEmail, "new@north.test");
});
