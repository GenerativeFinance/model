import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { approvalDesk, createDirectory } = await import(`./${variant}/approvals.ts`);

test("approval follows membership at the time of the request", async () => {
  const members = [
    { userId: "alice", organizationId: "org-north", role: "admin", active: true },
    { userId: "vera", organizationId: "org-north", role: "viewer", active: true },
  ];
  const expenses = ["e1", "e2"].map((id) => ({ id, organizationId: "org-north", submittedBy: "omar", approvedBy: null }));
  const app = approvalDesk(createDirectory(members), expenses);
  assert.equal((await app.request("POST", "/expenses/e1/approve", alice)).status, 200);
  assert.equal((await app.request("POST", "/expenses/e2/approve", vera)).status, 403);
  assert.equal((await app.request("POST", "/expenses/e2/approve", bruno)).status, 403);
  members[0].role = "viewer";
  assert.equal((await app.request("POST", "/expenses/e2/approve", alice)).status, 403);
  assert.equal(expenses[1].approvedBy, null);
});
