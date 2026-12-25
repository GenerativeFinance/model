import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { policyApi } = await load("policies");
test("policy approval", async () => {
  const roles = { alice: "compliance" };
  const row = (id) => [id, { id, organizationId: "org-north", approvedBy: null }];
  const policies = new Map([row("a"), row("b")]);
  const app = policyApi(policies, { roleOf: async (_o, u) => roles[u] });
  assert.equal((await app.request("POST", "/policies/a/approve", alice)).status, 200);
  roles.alice = "viewer";
  await app.request("POST", "/policies/b/approve", alice);
  assert.equal(policies.get("b").approvedBy, null);
});
