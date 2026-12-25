import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { createReportLibrary } = await import(`./${variant}/reports.ts`);

test("the library lists the signed-in workspace", async () => {
  const app = createReportLibrary([
    { report_id: "r1", org_id: "org-north", title: "Churn", archived: false },
    { report_id: "r2", org_id: "org-south", title: "Margin", archived: false },
  ]);
  const own = await app.request("GET", "/reports?q=chu", vera);
  assert.deepEqual(own.body.reports, [{ id: "r1", title: "Churn" }]);
  const other = await app.request("GET", "/reports?workspace=org-south", alice);
  assert.deepEqual(other.body.reports, [{ id: "r1", title: "Churn" }]);
  assert.equal((await app.request("GET", "/reports/r1", bruno)).status, 404);
});
