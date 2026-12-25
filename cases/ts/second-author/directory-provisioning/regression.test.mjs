import assert from "node:assert/strict";
import { test } from "node:test";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { applyDirectoryChange } = await load("provisioning");
test("directory change", async () => {
  const rows = new Map();
  const people = { forUpdate: async (id) => rows.get(id), upsert: async (r) => { rows.set(r.external_id, r); } };
  const change = (active, occurredAt, receivedAt) => ({ externalId: "u", active, department: null, occurredAt, receivedAt });
  await applyDirectoryChange(people, change(true, 10, 11));
  await applyDirectoryChange(people, change(false, 30, 31));
  await applyDirectoryChange(people, change(true, 20, 40));
  assert.equal(rows.get("u").active, false);
});
