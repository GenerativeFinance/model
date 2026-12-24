import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { datasetApi } = await load("grants");
test("dataset access", async () => {
  const grant = { organizationId: "org-north", datasetId: "d", grantedAt: "2025-01-01T00:00:00Z", expiresAt: "2026-01-01T00:00:00Z", revokedAt: null };
  let at = new Date("2025-06-01T00:00:00Z");
  const app = datasetApi({ d: { title: "Rates", rows: [1] } }, [grant], () => at);
  assert.equal((await app.request("GET", "/datasets/d/rows", alice)).status, 200);
  assert.equal((await app.request("GET", "/datasets/d/rows", bruno)).status, 403);
  at = new Date("2026-06-01T00:00:00Z");
  assert.equal((await app.request("GET", "/datasets/d/rows", alice)).status, 403);
});
