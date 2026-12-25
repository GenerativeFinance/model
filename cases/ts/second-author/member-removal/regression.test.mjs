import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { membersApi } = await load("members");
const m = (userId, role) => ({ userId, organizationId: "org-north", role, removedAt: null });
test("member removal", async () => {
  const rows = [m("alice", "viewer"), m("vera", "viewer")];
  const app = membersApi(rows, () => "2026-01-01");
  await app.request("DELETE", "/members/vera", alice);
  assert.equal(rows[1].removedAt, null);
  rows[0].role = "admin";
  assert.equal((await app.request("DELETE", "/members/vera", alice)).status, 200);
});
