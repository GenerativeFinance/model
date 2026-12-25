import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { studioApi } = await import(`./${variant}/studio-api.ts`);
const { billingLine, renderStudioHeader } = await import(`./${variant}/studio-page.ts`);

const DAY = 24 * 60 * 60 * 1000;

test("rooms are created by current admins with a live subscription", async () => {
  const members = new Map([["alice", { role: "admin", organizationId: "org-north" }], ["vera", { role: "viewer", organizationId: "org-north" }]]);
  const subscription = { paidThrough: 10 * DAY, endedAt: null };
  const rooms = new Set();
  let now = 12 * DAY;
  const app = studioApi({ members, subscriptions: new Map([["org-north", subscription]]), rooms }, () => now);
  const create = (who) => app.request("POST", "/rooms/blue", who).then((r) => r.status);
  assert.equal(await create(alice), 201);
  assert.equal(await create(vera), 403);
  assert.equal(await create(bruno), 403);
  now = 13 * DAY;
  assert.equal(await create(alice), 402);
  now = 9 * DAY;
  subscription.endedAt = 8 * DAY;
  assert.equal(await create(alice), 402);
  subscription.endedAt = null;
  members.get("alice").role = "viewer";
  assert.equal(await create(alice), 403);
  assert.deepEqual([...rooms], ["org-north/blue"]);
});

test("the header reports settlement", () => {
  assert.doesNotMatch(billingLine({ checkoutStatus: "complete", settledAt: null }), /Paid/);
  assert.match(renderStudioHeader(vera, { checkoutStatus: "complete", settledAt: "2031-02-03T00:00:00Z" }), /Paid on 2031-02-03/);
});
