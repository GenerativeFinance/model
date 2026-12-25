import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { invoiceRows } = await load("invoice-table");
test("invoice badges", () => {
  const invoices = [{ id: "i1", number: "1", dueOn: "2026-02-01" }];
  const badge = (settlements, search) => invoiceRows(invoices, settlements, search, "2026-01-01")[0].badge;
  assert.equal(badge([], ""), "Due");
  assert.equal(badge([{ invoiceId: "i1", accepted: true }], ""), "Paid");
  assert.notEqual(badge([], "?checkout=success&invoice=i1"), "Paid");
});
