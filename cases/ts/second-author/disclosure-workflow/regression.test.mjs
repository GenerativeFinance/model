import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { disclosureApi } = await load("disclosures");
test("disclosure status", async () => {
  const row = { id: "d1", organization_id: "org-north", status: "draft", revision: 1 };
  const app = disclosureApi({
    findDisclosure: async (id, org) => (id === row.id && org === row.organization_id ? { ...row } : null),
    updateDisclosure: async (_id, rev, patch) => rev === row.revision && Boolean(Object.assign(row, patch)),
  });
  await app.request("PUT", "/disclosures/d1/status", alice, { status: "filed" });
  assert.equal(row.status, "draft");
  for (const status of ["in_review", "signed", "filed"]) assert.equal((await app.request("PUT", "/disclosures/d1/status", alice, { status })).status, 200);
});
