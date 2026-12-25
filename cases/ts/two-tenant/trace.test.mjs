// Two organizations through one story: sign-in, change of organization, marketplace read, revoked entitlement, retry.
import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno } from "../_lib/app.ts";

const load = (id) => import(`../${id}/${process.env.VARIANT}/api.ts`);
const [listings, roles, entitlement, checkout, settlement] = await Promise.all(
  ["listing-read", "session-role", "entitlement-check", "checkout-retry", "settlement-webhook"].map(load),
);

test("two organizations stay apart through sign-in, change, read, revocation and retry", async () => {
  const store = {
    memberships: [
      { userId: "alice", organizationId: "org-north", role: "admin" },
      { userId: "alice", organizationId: "org-south", role: "viewer" },
      { userId: "bruno", organizationId: "org-south", role: "admin" },
    ],
    listings: [{ id: "l-north", organizationId: "org-north", title: "North model" }],
    entitlements: [{ organizationId: "org-north", modelId: "m1", state: "active", validUntil: "2027-01-01T00:00:00Z" }],
    ledger: [],
  };
  const now = Date.parse("2026-12-24T00:00:00Z");
  const market = listings.build(store);
  const publishing = roles.build(store);
  const path = "/v1/marketplace/listings";

  assert.equal((await market.request("GET", `${path}/l-north`, alice)).status, 200, "owner reads its listing");
  assert.equal((await market.request("GET", `${path}/l-north`, bruno)).status, 404, "other organization sees nothing");

  // Alice switches to org-south, where she is only a viewer. Her old role must not come with her.
  const switched = { ...alice, organizationId: "org-south" };
  assert.equal((await market.request("GET", `${path}/l-north`, switched)).status, 404, "old listing is out of reach");
  assert.equal((await publishing.request("POST", path, switched, { title: "x" })).status, 403, "old role is gone");

  assert.equal(entitlement.mayRun(store, "org-north", "m1", now), true);
  assert.equal(entitlement.mayRun(store, "org-south", "m1", now), false);
  store.entitlements[0].state = "revoked";
  assert.equal(entitlement.mayRun(store, "org-north", "m1", now), false, "revocation applies at once");

  // The provider charges, then the reply is lost and the client retries.
  const charges = new Map();
  let calls = 0;
  const provider = {
    async charge({ amountMinor, idempotencyKey }) {
      charges.set(idempotencyKey, amountMinor);
      if (++calls === 1) throw new Error("reply lost");
      return idempotencyKey;
    },
  };
  await checkout.charge(provider, { organizationId: "org-north", operationId: "op-1", amountMinor: "1250" });
  assert.equal(charges.size, 1, "one charge for one operation");
  const event = { id: "evt-1", orderId: "o-1", amountMinor: "1250" };
  settlement.settle(store, event);
  settlement.settle(store, event);
  assert.equal(store.ledger.length, 1, "one ledger entry for one event");
});
