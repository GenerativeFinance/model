import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno, vera } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { shareApi } = await load("shares");
test("partner shares", async () => {
  let at = 0;
  const state = {
    models: new Map([["m", { id: "m", organizationId: "org-north", name: "WACC", formula: "secret" }]]),
    shares: [], organizations: new Set(["org-north", "org-south"]),
    members: [alice, bruno, vera].map(({ userId, organizationId, role }) => ({ userId, organizationId, role })),
  };
  const app = shareApi(state, () => at);
  const read = (who) => app.request("GET", "/models/m", who);
  const body = { organizationId: "org-south", days: 1 };
  assert.equal((await read(bruno)).status, 404);
  assert.equal((await app.request("POST", "/models/m/shares", bruno, body)).status, 404);
  assert.equal((await app.request("POST", "/models/m/shares", vera, body)).status, 403);
  assert.equal((await app.request("POST", "/models/m/shares", alice, body)).status, 201);
  assert.deepEqual((await read(bruno)).body, { id: "m", name: "WACC", sharedBy: "org-north" });
  at = 86_400_000;
  assert.equal((await read(bruno)).status, 404);
  assert.equal((await app.request("POST", "/models/m/shares", alice, body)).status, 201);
  assert.equal((await app.request("DELETE", "/models/m/shares/org-south", alice)).status, 200);
  assert.equal((await read(bruno)).status, 404);
});
