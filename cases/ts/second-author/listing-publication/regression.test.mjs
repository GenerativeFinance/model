import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, vera } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { listingApi } = await load("api");
const { publishButton, publishRequest } = await load("web");
test("listing publication", async () => {
  const listings = [{ id: "l1", sellerOrganizationId: "org-north", title: "DCF pack", state: "draft" }];
  const app = listingApi(listings);
  assert.equal(publishButton(listings[0], vera).disabled, true);
  const { method, path } = publishRequest(listings[0]);
  await app.request(method, path, vera);
  assert.equal(listings[0].state, "draft");
  assert.equal((await app.request(method, path, alice)).status, 200);
});
