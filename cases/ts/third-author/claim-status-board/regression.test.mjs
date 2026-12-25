import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { claimsApi } = await import(`./${variant}/claims-api.ts`);
const { renderClaimsPage } = await import(`./${variant}/claims-page.ts`);

const record = (id, missingDocuments, decision) =>
  ({ id, organizationId: "org-north", submittedOn: "2031-01-02", missingDocuments, decision });

test("each claim from the API has its label on the page", async () => {
  const app = claimsApi([record("1", [], null), record("2", ["photo"], null), record("3", [], "accepted"), record("4", [], "rejected")]);
  const html = renderClaimsPage((await app.request("GET", "/claims", vera)).body);
  for (const label of ["In review", "Accepted", "Rejected", "Documents needed"]) assert.ok(html.includes(label), label);
  assert.ok(!html.includes("Unknown"));
  assert.equal(renderClaimsPage((await app.request("GET", "/claims", bruno)).body), "<p>No claims yet</p>");
});
