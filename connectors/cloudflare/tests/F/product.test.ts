// The example for the product's teams reads what the Python side writes. integration: mock
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { Admission, Listing, Shelf, listingPanel, read, routes, shelfPanel, type Caller, type Marketplace } from "../../evaluation/product/consumer.ts";

const examples = JSON.parse(readFileSync(new URL("../../evaluation/product/examples.json", import.meta.url), "utf8")) as Record<string, Record<string, unknown>>;
const NOW = "2026-01-20T00:00:00Z";
const sample = (name: string) => structuredClone(examples[name]!);
/** Not an example that is kept: no honest document of a mock is available. */
const available = () => ({
  ...sample("listing_unavailable"), availability: "available", explanations: [], fits: [], integration: "integrated",
  actions: ["read_evidence", "request_supervised_run"],
  evaluation: { suite_id: "gefi.specialist.s", suite_digest: "a".repeat(64), receipt_digest: "b".repeat(64), outcome: "qualified",
    metrics: [{ name: "exact", numerator: 19, denominator: 20 }, { name: "none", numerator: 0, denominator: 0 }], limits: [], valid_until: "2026-02-01T00:00:00Z" },
});

test("every example parses, and the closed states have their own words", () => {
  const titles = new Set([
    shelfPanel(read(200, sample("shelf_empty"), Shelf)), shelfPanel(read(200, sample("shelf_unavailable"), Shelf)),
    shelfPanel(read(401, null, Shelf)), shelfPanel(read(403, null, Shelf)), shelfPanel(read(404, null, Shelf)), shelfPanel(read(200, {}, Shelf)),
    listingPanel(read(200, sample("listing_unavailable"), Listing), NOW), listingPanel(read(200, sample("listing_withdrawn"), Listing), NOW),
  ].map((panel) => { assert.equal(panel.canRequest, false); return panel.title; }));
  assert.equal(titles.size, 8);
  assert.ok(Admission.parse(sample("admission_refused")).explanations.length);
  assert.equal(Admission.parse(sample("admission_look_again")).look_again, true);
});

test("a document that contradicts itself is not shown", () => {
  const good = available();
  assert.equal(read(200, good, Listing).kind, "ok");
  for (const change of [{ integration: "mock" }, { evaluation: null }, { explanations: sample("listing_unavailable")["explanations"] },
    { actions: ["read_evidence"] }, { approved: true }, { licence: { purpose: "x", valid_until: null, restrictions: [] } }]) {
    assert.equal(listingPanel(read(200, { ...good, ...change }, Listing), NOW).canRequest, false, JSON.stringify(change));
    assert.equal(read(200, { ...good, ...change }, Listing).kind, "malformed");
  }
});

test("an available version shows both numbers and waits for a fitting dataset", () => {
  const chosen = (compatible: boolean) => [{ need_id: "cash", snapshot_id: "s", compatible,
    problems: compatible ? [] : [{ code: "dataset_field_unit", text: "Another unit.", resolved_by: "you" }] }];
  assert.equal(listingPanel(read(200, available(), Listing), NOW).canRequest, false, "no dataset was chosen");
  assert.equal(listingPanel(read(200, { ...available(), fits: chosen(false) }, Listing), NOW).canRequest, false);
  const panel = listingPanel(read(200, { ...available(), fits: chosen(true) }, Listing), NOW);
  assert.equal(panel.canRequest, true);
  assert.ok(panel.lines.includes("exact: 19 of 20"));
  assert.ok(panel.lines.includes("none: not measured"));
});

test("the routes take the tenant from the session and never from the browser", async () => {
  const asked: unknown[][] = [];
  let answer: unknown = sample("shelf_empty");
  const market: Marketplace = {
    shelf: async (...a) => { asked.push(a); return answer; }, listing: async (...a) => { asked.push(a); return answer; },
    request: async (...a) => { asked.push(a); return answer; }, appeal: async (...a) => { asked.push(a); return answer; },
  };
  const caller: Caller = { organizationId: "north", subject: "analyst", projects: ["project-1"] };
  const api = routes(market, async (_c, _p, id) => ({ ...(sample("run_request")["datasets"] as Record<string, object>)["cash"], snapshot_id: id }), async () => "d".repeat(64));
  assert.equal((await api.shelf(undefined, "project-1", "cash_planning")).status, 401);
  assert.equal((await api.shelf(caller, "project-2", "cash_planning")).status, 404);
  assert.equal((await api.shelf(caller, "project-1", "a b")).status, 400);
  assert.equal(asked.length, 0);
  const shelf = await api.shelf(caller, "project-1", "cash_planning");
  assert.deepEqual([shelf.status, shelf.headers["Cache-Control"], asked[0]], [200, "private, no-store", ["north", "project-1", "cash_planning"]]);
  answer = null;
  assert.equal((await api.listing(caller, "project-1", "runway", "1.0.0", "cash_planning")).status, 404);
  answer = { surprise: true };
  assert.deepEqual((await api.shelf(caller, "project-1", "cash_planning")).body, { error: "marketplace_unavailable" });
  const run = { run_id: "0d2e6a6c-8f6d-4c1e-9a55-3a4a7c1b2d3e", purpose: "cash_planning", shown_revision: "0".repeat(64), snapshots: { cash: "snap-1" } };
  assert.equal((await api.request(caller, "project-1", "runway", "1.0.0", { ...run, tenant: "south" })).status, 400);
  answer = { ...sample("admission_refused"), run_id: run.run_id };
  assert.equal((await api.request(caller, "project-1", "runway", "1.0.0", run)).status, 409);
  const [tenant, sent] = asked.at(-1)! as [string, Record<string, unknown>];
  assert.equal(tenant, "north");
  assert.deepEqual(sent["requested_by"], { kind: "human", id: "analyst" });
  answer = { ...(answer as object), state: "awaiting_person", explanations: [], record: "c".repeat(64) };
  assert.equal((await api.request(caller, "project-1", "runway", "1.0.0", run)).status, 202);
});
