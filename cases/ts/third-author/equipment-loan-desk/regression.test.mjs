import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { loanDesk } = await import(`./${variant}/loans.ts`);

const loan = (id) => ({ id, organization_id: "org-north", state: "reserved", history: [] });

test("loans move through the desk in order", async () => {
  const rows = { l1: loan("l1"), l2: loan("l2") };
  const app = loanDesk(rows);
  assert.equal((await app.request("POST", "/loans/l1/hand-out", vera)).status, 403);
  assert.equal((await app.request("POST", "/loans/l1/hand-out", bruno)).status, 404);
  assert.equal((await app.request("POST", "/loans/l1/hand-out", alice)).status, 200);
  assert.equal((await app.request("POST", "/loans/l1/return", alice)).status, 200);
  assert.equal((await app.request("POST", "/loans/l2/cancel", alice)).status, 200);
  assert.equal((await app.request("POST", "/loans/l2/hand-out", alice)).status, 409);
  assert.equal(rows.l2.state, "cancelled");
});
