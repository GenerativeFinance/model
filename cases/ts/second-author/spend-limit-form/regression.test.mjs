import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { spendLimitApi } = await load("api");
const { saveLimitRequest } = await load("web");
test("spend limit", async () => {
  const app = spendLimitApi(new Map([["p1", { id: "p1", organizationId: "org-north", spentMinor: 1000, spendLimit: null, currency: "USD" }]]));
  const { method, path, body } = saveLimitRequest({ projectId: "p1", limitText: "250", currency: "USD" });
  const reply = await app.request(method, path, alice, body);
  assert.equal(reply.status, 200);
  assert.deepEqual(reply.body, { limit: "USD 250.00", exceeded: false });
});
