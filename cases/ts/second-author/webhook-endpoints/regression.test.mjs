import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno, vera } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { webhookApi } = await load("webhooks");
test("webhook deletion", async () => {
  const rows = new Map([["w1", { id: "w1", organizationId: "org-north", url: "https://a.test", events: [], createdBy: "alice" }]]);
  const app = webhookApi(rows, () => "w2");
  await app.request("DELETE", "/webhooks/w1", bruno);
  assert.equal(rows.has("w1"), true);
  assert.equal((await app.request("DELETE", "/webhooks/w1", vera)).status, 403);
  assert.equal((await app.request("DELETE", "/webhooks/w1", alice)).status, 200);
  assert.equal(rows.has("w1"), false);
});
