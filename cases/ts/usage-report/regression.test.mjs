import assert from "node:assert/strict";
import { test } from "node:test";
import { bruno } from "../_lib/app.ts";
const { build } = await import(`./${process.env.VARIANT}/api.ts`);

test("the organization comes from the verified principal, not from the request", async () => {
  const app = build({ usage: [{ organizationId: "org-north", units: 7 }, { organizationId: "org-south", units: 1 }] });
  const reply = await app.request("GET", "/v1/billing/usage?organizationId=org-north", bruno);
  assert.deepEqual(reply.body.items, [{ organizationId: "org-south", units: 1 }]);
});
