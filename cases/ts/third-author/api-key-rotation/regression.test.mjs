import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { ApiKeyController } = await import(`./${variant}/api-keys.ts`);

test("keys are managed by administrators", async () => {
  const { app } = new ApiKeyController([{ id: "k1", organizationId: "org-north", version: 1, revoked: false }]);
  assert.equal((await app.request("POST", "/api-keys/k1/rotate", alice)).body.version, 2);
  assert.equal((await app.request("POST", "/api-keys/k1/rotate", bruno)).status, 404);
  assert.equal((await app.request("DELETE", "/api-keys/k1", vera)).status, 403);
  assert.equal((await app.request("POST", "/api-keys/k1/rotate", vera)).status, 403);
  assert.equal((await app.request("GET", "/api-keys", vera)).body[0].version, 2);
});
