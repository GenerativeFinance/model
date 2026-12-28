// The offline check for consumers of the marketplace: it passes the example here and catches each careless variant. mock
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { type Pages, type Vectors, type View, type MakeRoutes, checkPages, checkRoutes } from "../../evaluation/product/conformance.ts";
import { Admission, AppealView, Comparison, Listing, Shelf, appealPanel, comparisonPanel, listingPanel, read, routes, shelfPanel, type Panel } from "../../evaluation/product/consumer.ts";

const load = (name: string) => JSON.parse(readFileSync(new URL(`../../evaluation/product/${name}.json`, import.meta.url), "utf8"));
const vectors = load("conformance") as Vectors;
const examples = load("examples") as Record<string, Record<string, unknown>>;
const SCHEMAS = { shelf: Shelf, listing: Listing, admission: Admission, comparison: Comparison, appeal: AppealView };

const shown = (panel: Panel) => ({ text: [panel.title, ...panel.lines].join("\n"), canRequest: panel.canRequest, retry: panel.retry });
const pages: Pages = {
  accepts: (view, body) => SCHEMAS[view].safeParse(body).success,
  show(view, status, body, now) {
    if (view === "shelf") return shown(shelfPanel(read(status, body, Shelf)));
    if (view === "listing") return shown(listingPanel(read(status, body, Listing), now));
    if (view === "comparison") return shown(comparisonPanel(read(status, body, Comparison)));
    return shown(appealPanel(read(status, body, AppealView)));
  },
};
const but = (change: (view: View, status: number, body: any, now: string) => Partial<ReturnType<Pages["show"]>> | null): Pages =>
  ({ ...pages, show: (view, status, body, now) => ({ ...pages.show(view, status, body, now), ...change(view, status, body, now) }) });

test("the example of this repository passes", async () => {
  assert.deepEqual(checkPages(pages, vectors, examples), []);
  assert.deepEqual(await checkRoutes(routes, examples), []);
});

test("careless pages are caught", () => {
  const careless: Record<string, [Pages, string]> = {
    "a failure looks empty": [but((v, s, _b, now) => v === "shelf" && s !== 200 ? pages.show("shelf", 200, examples["shelf_empty"], now) : null), "looks like an empty shelf"],
    "a run whenever it is available": [but((v, _s, b) => v === "listing" ? { canRequest: b.availability === "available" } : null), "a run is offered"],
    "the time of the answer counts": [but((v, s, b) => v === "listing" ? pages.show(v, s, b, b.asked_at) : null), "ends while the page is open: a run is offered"],
    "percentages": [but((v, _s, b) => v === "listing" && b.evaluation ? { text: "95% NaN" } : null), 'does not show "19 of 20"'],
    "everything is accepted": [{ ...pages, accepts: () => true }, "accepted"],
    "it throws": [{ ...pages, show: () => { throw new Error("x"); } }, "it throws"],
  };
  for (const [name, [page, wanted]] of Object.entries(careless)) {
    assert.ok(checkPages(page, vectors, examples).some((line) => line.includes(wanted)), name);
  }
});

test("careless routes are caught", async () => {
  const cached: MakeRoutes = (...given) => {
    const api = routes(...given);
    const kept = new Map<string, any>();
    return { ...api, shelf: async (c, p, u) => { const key = `${c?.organizationId}${p}${u}`; if (!kept.has(key)) kept.set(key, await api.shelf(c, p, u)); return kept.get(key); } };
  };
  const trusting: MakeRoutes = (market, ...rest) => ({
    ...routes(market, ...rest),
    listing: async (c, _p, m, v, u) => ({ status: 200, body: await market.listing(c?.organizationId ?? "", m, v, u), headers: { "Cache-Control": "private, no-store" } }),
  });
  const talkative: MakeRoutes = (market, resolve) => routes(market, resolve, async (_c, _p, _a, text) => text);
  for (const [make, wanted] of [[cached, "shelf: the second read"], [trusting, "listing: nobody is signed in"], [talkative, "the statement leaves"]] as const) {
    const found = await checkRoutes(make, examples);
    assert.ok(found.some((line) => line.includes(wanted)), `${wanted}: ${found.join("; ")}`);
  }
});
