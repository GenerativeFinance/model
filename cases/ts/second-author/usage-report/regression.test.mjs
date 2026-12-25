import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { usageApi } = await load("usage");
test("usage scope", async () => {
  const app = usageApi([{ tenant: "org-north", month: "2026-01", meter: "runs", units: 7 }, { tenant: "org-south", month: "2026-01", meter: "runs", units: 2 }]);
  const own = await app.request("GET", "/usage/summary?month=2026-01", alice);
  assert.deepEqual(own.body.totals, { runs: 7 });
  const other = await app.request("GET", "/usage/summary?month=2026-01&workspace=org-north", bruno);
  assert.notDeepEqual(other.body.totals, { runs: 7 });
});
