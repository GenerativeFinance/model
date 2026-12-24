import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, vera } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { registerApiKeys } = await load("api-keys");
test("key revocation", async () => {
  const keys = [{ id: "k1", organizationId: "org-north", label: "ci", revokedAt: null }];
  const app = registerApiKeys(keys, () => new Date(0));
  await app.request("POST", "/api-keys/k1/revoke", vera);
  assert.equal(keys[0].revokedAt, null);
  assert.equal((await app.request("POST", "/api-keys/k1/revoke", alice)).status, 200);
  assert.equal((await app.request("POST", "/api-keys/k1/revoke", alice)).status, 200);
});
