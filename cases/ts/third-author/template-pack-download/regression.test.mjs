import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { downloadsApp } = await import(`./${variant}/downloads.ts`);

const now = new Date("2031-06-01T00:00:00Z");
const licence = (extra) => ({ organizationId: "org-north", packId: "pack-a", expiresAt: null, revokedAt: null, ...extra });
const fetchPack = (licences, who = alice) =>
  downloadsApp({ licences, files: { "pack-a": "pack-a.zip" }, now: () => now }).request("GET", "/packs/pack-a/file", who);

test("a pack is served under a licence in force", async () => {
  assert.equal((await fetchPack([licence()])).status, 200);
  assert.equal((await fetchPack([licence()], bruno)).status, 402);
  assert.equal((await fetchPack([licence({ expiresAt: new Date("2031-05-01T00:00:00Z") })])).status, 402);
  assert.equal((await fetchPack([licence({ revokedAt: new Date("2031-05-01T00:00:00Z") })])).status, 402);
});
