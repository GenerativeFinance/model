import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);

test("losing a role or a membership takes effect before the session ends", async () => {
  const membership = { userId: "alice", organizationId: "org-north", role: "admin" };
  const store = { memberships: [membership], listings: [] };
  const app = build(store);
  const publish = () => app.request("POST", "/v1/marketplace/listings", alice, { title: "Model" });
  assert.equal((await publish()).status, 201);
  membership.role = "viewer";
  assert.equal((await publish()).status, 403);
  store.memberships = [];
  assert.equal((await publish()).status, 403);
  assert.equal(store.listings.length, 1);
});
