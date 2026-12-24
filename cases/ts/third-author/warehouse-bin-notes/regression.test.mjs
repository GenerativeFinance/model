import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { buildWarehouseApi } = await import(`./${variant}/bins.ts`);

test("bin notes are edited within the caller's own warehouses", async () => {
  const { app, repository } = buildWarehouseApi();
  repository.warehouses.set("w1", { id: "w1", organizationId: "org-north", city: "Aville" });
  repository.warehouses.set("w2", { id: "w2", organizationId: "org-south", city: "Beton" });
  repository.bins.set("b1", { id: "b1", warehouseId: "w1", label: "A-1", note: "" });
  repository.bins.set("b2", { id: "b2", warehouseId: "w2", label: "B-1", note: "fragile" });
  assert.equal((await app.request("PUT", "/warehouses/w1/bins/b1/note", alice, { note: "ok" })).status, 200);
  assert.equal((await app.request("PUT", "/warehouses/w1/bins/b1/note", vera, { note: "x" })).status, 403);
  assert.equal((await app.request("PUT", "/warehouses/w1/bins/b1/note", bruno, { note: "x" })).status, 404);
  assert.equal((await app.request("PUT", "/warehouses/w1/bins/b2/note", alice, { note: "x" })).status, 404);
  assert.equal(repository.bins.get("b2").note, "fragile");
});
