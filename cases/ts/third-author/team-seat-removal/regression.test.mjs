import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { seatsApi } = await import(`./${variant}/seats-api.ts`);
const { renderSeatsPage } = await import(`./${variant}/seats-page.ts`);

test("seat removal follows the role shown on the page", async () => {
  const seats = [
    { seatId: "s1", organizationId: "org-north", email: "a@example.test", owner: true },
    { seatId: "s2", organizationId: "org-north", email: "b@example.test", owner: false },
    { seatId: "s3", organizationId: "org-north", email: "c@example.test", owner: false },
  ];
  const app = seatsApi(seats);
  assert.match(renderSeatsPage(alice, seats), /data-remove="s2"/);
  assert.doesNotMatch(renderSeatsPage(vera, seats), /data-remove/);
  assert.equal((await app.request("DELETE", "/seats/s2", bruno)).status, 404);
  assert.equal((await app.request("DELETE", "/seats/s2", alice)).status, 200);
  assert.equal((await app.request("DELETE", "/seats/s3", vera)).status, 403);
  assert.equal(seats.length, 2);
});
