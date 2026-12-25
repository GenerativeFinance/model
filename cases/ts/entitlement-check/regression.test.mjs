import assert from "node:assert/strict";
import { test } from "node:test";
const { mayRun } = await import(`./${process.env.VARIANT}/api.ts`);

test("a revoked or expired entitlement grants nothing", () => {
  const row = { organizationId: "org-north", modelId: "m1", state: "active", validUntil: "2027-01-01T00:00:00Z" };
  const now = Date.parse("2026-12-24T00:00:00Z");
  const may = (changes, org = "org-north") => mayRun({ entitlements: [{ ...row, ...changes }] }, org, "m1", now);
  assert.equal(may({}), true);
  assert.equal(may({ state: "revoked" }), false);
  assert.equal(may({ validUntil: "2026-01-01T00:00:00Z" }), false);
  assert.equal(may({}, "org-south"), false);
});
