// Does a consumer of the marketplace's documents keep their rules? Offline, for the product's own implementation as much as
// for `consumer.ts` here. Copy this file with `conformance.json` and `examples.json`, and call `checkPages` and `checkRoutes`.
//
// It returns what is wrong and throws nothing. An empty list means that these cases pass, and not that a page is good.
import type { Caller, Marketplace, Reply } from "./consumer.ts";

type Body = Record<string, unknown>;
export type View = "shelf" | "listing" | "admission" | "comparison" | "appeal";
export interface Shown { text: string; canRequest: boolean; retry: boolean }
/** What the pages do with one answer of the API. `null`: the body was refused as malformed. */
export interface Pages { accepts(view: View, body: unknown): boolean; show(view: View, status: number, body: unknown, now: string): Shown }
export interface Vectors { now: string; cases: Case[] }
interface Case {
  name: string; view: View; example: string; patch: Body; valid: boolean;
  can_request?: boolean; retry?: boolean; shows?: string[]; never?: string[]; not_like?: string;
}

/** `null` in a patch removes nothing: only a key that ends in `+` adds to a list, and `complete: null` stands for a missing field. */
export function bodyOf(found: Case, examples: Record<string, Body>): Body {
  const body = structuredClone(examples[found.example]!);
  for (const [key, value] of Object.entries(found.patch)) {
    if (key.endsWith("+")) body[key.slice(0, -1)] = [...body[key.slice(0, -1)] as unknown[], ...value as unknown[]];
    else if (key === "complete" && value === null) delete body[key];
    else body[key] = value;
  }
  return body;
}

const PANELS: ReadonlySet<View> = new Set(["shelf", "listing", "comparison", "appeal"]);

export function checkPages(pages: Pages, vectors: Vectors, examples: Record<string, Body>): string[] {
  const wrong: string[] = [];
  const texts = new Map<string, string>();
  const attempt = (name: string, step: () => void) => { try { step(); } catch { wrong.push(`${name}: it throws`); } };
  for (const one of vectors.cases) attempt(one.name, () => {
    const body = bodyOf(one, examples);
    if (pages.accepts(one.view, body) !== one.valid) wrong.push(`${one.name}: ${one.valid ? "refused" : "accepted"}`);
    if (!PANELS.has(one.view)) return;
    const shown = pages.show(one.view, 200, body, vectors.now);
    texts.set(one.name, shown.text);
    if (shown.canRequest !== (one.can_request ?? false)) wrong.push(`${one.name}: a run is ${shown.canRequest ? "" : "not "}offered`);
    if (one.retry !== undefined && shown.retry !== one.retry) wrong.push(`${one.name}: a retry is ${shown.retry ? "" : "not "}offered`);
    for (const text of one.shows ?? []) if (!shown.text.includes(text)) wrong.push(`${one.name}: it does not show "${text}"`);
    for (const text of one.never ?? []) if (shown.text.includes(text)) wrong.push(`${one.name}: it shows "${text}"`);
    if (one.not_like && texts.get(one.not_like) === shown.text) wrong.push(`${one.name}: it looks like "${one.not_like}"`);
  });
  const empty = texts.get("nothing qualifies");
  for (const status of [0, 401, 403, 404, 500, 503]) attempt(`status ${status}`, () => {
    // A failure with the body of a good answer is still a failure.
    const shown = pages.show("shelf", status, examples["shelf_empty"], vectors.now);
    if (shown.canRequest) wrong.push(`status ${status}: a run is offered`);
    if (shown.text === empty) wrong.push(`status ${status}: it looks like an empty shelf`);
  });
  return wrong;
}

export type Routes = {
  shelf(caller: Caller | undefined, project: string, purpose: string): Promise<Reply>;
  listing(caller: Caller | undefined, project: string, model: string, version: string, purpose: string): Promise<Reply>;
  request(caller: Caller | undefined, project: string, model: string, version: string, body: unknown): Promise<Reply>;
  appeal(caller: Caller | undefined, project: string, model: string, version: string, body: unknown): Promise<Reply>;
};
export type MakeRoutes = (market: Marketplace, resolveSnapshot: (c: Caller, p: string, id: string) => Promise<object | null>,
  keepStatement: (c: Caller, p: string, appeal: string, text: string) => Promise<string>) => Routes;

/** Tenants, projects and answers that must not get through, against a marketplace that says whatever a case tells it to. */
export async function checkRoutes(make: MakeRoutes, examples: Record<string, Body>): Promise<string[]> {
  const wrong: string[] = [];
  const asked: { route: string; tenant: string; rest: unknown[] }[] = [];
  let answer: () => unknown = () => null;
  const say = (route: string) => async (tenant: string, ...rest: unknown[]) => { asked.push({ route, tenant, rest }); return answer(); };
  const secret = "I disagree, and here is why";
  const api = make({ shelf: say("shelf"), listing: say("listing"), request: say("request"), appeal: say("appeal") } as Marketplace,
    async (_c, _p, id) => id === "foreign" ? null : { snapshot_id: id }, async () => "d".repeat(64));
  const north: Caller = { organizationId: "north", subject: "analyst", projects: ["project-1"] };
  const id = "0d2e6a6c-8f6d-4c1e-9a55-3a4a7c1b2d3e";
  const run = { run_id: id, purpose: "cash_planning", shown_revision: "0".repeat(64), snapshots: { cash: "snap-1" } };
  const appeal = { appeal_id: id, purpose: "cash_planning", shown_revision: "0".repeat(64), about: ["version_suspended"], statement: secret };
  const listing = examples["listing_unavailable"]!;
  const [model, version] = [String(listing["model_id"]), String(listing["version"])];
  const calls = {
    shelf: (c?: Caller, p = "project-1") => api.shelf(c, p, "cash_planning"),
    listing: (c?: Caller, p = "project-1") => api.listing(c, p, model, version, "cash_planning"),
    request: (c?: Caller, p = "project-1", more: Body = {}) => api.request(c, p, model, version, { ...run, ...more }),
    appeal: (c?: Caller, p = "project-1", more: Body = {}) => api.appeal(c, p, model, version, { ...appeal, ...more }),
  };
  async function expect(name: string, call: () => Promise<Reply>, status: number, reaches: boolean): Promise<Reply | null> {
    const before = asked.length;
    try {
      const got = await call();
      if (got.status !== status) wrong.push(`${name}: ${got.status} instead of ${status}`);
      if (got.headers["Cache-Control"] !== "private, no-store") wrong.push(`${name}: the answer may be cached`);
      if ((asked.length > before) !== reaches) wrong.push(`${name}: the marketplace was ${reaches ? "not " : ""}asked`);
      return got;
    } catch {
      wrong.push(`${name}: it throws`);
      return null;
    }
  }
  const good: Record<keyof typeof calls, Body> = {
    shelf: examples["shelf_empty"]!, listing, request: { ...examples["admission_refused"]!, run_id: id }, appeal: { ...examples["appeal_received"]!, appeal_id: id },
  };
  for (const [route, call] of Object.entries(calls) as [keyof typeof calls, (c?: Caller, p?: string) => Promise<Reply>][]) {
    answer = () => good[route];
    await expect(`${route}: nobody is signed in`, () => call(undefined), 401, false);
    const foreign = await expect(`${route}: a project of somebody else`, () => call(north, "project-2"), 404, false);
    answer = () => null;
    const missing = await expect(`${route}: nothing there`, () => call(north), 404, true);
    if (JSON.stringify(foreign?.body) !== JSON.stringify(missing?.body)) wrong.push(`${route}: it tells foreign from missing`);
    answer = () => ({ ...good[route], approved: true });
    await expect(`${route}: an unknown field`, () => call(north), 503, true);
    answer = () => { throw new Error("internal host 10.0.0.1"); };
    const broken = await expect(`${route}: no answer`, () => call(north), 503, true);
    if (JSON.stringify(broken?.body ?? "").includes("10.0.0.1")) wrong.push(`${route}: it shows an internal error`);
    if (asked.at(-1)?.tenant !== "north") wrong.push(`${route}: the tenant is not the one of the session`);
  }
  answer = () => ({ ...good.listing, purpose: "trading", licence: { ...listing["licence"] as Body, purpose: "trading" } });
  await expect("listing: an answer about another purpose", () => calls.listing(north), 503, true);
  answer = () => ({ ...good.shelf, project_id: "project-9" });
  await expect("shelf: an answer about another project", () => calls.shelf(north), 503, true);
  // A right can end between two reads, so the second one asks again.
  answer = () => good.shelf;
  await calls.shelf(north);
  await expect("shelf: the second read", () => calls.shelf(north), 200, true);

  answer = () => good.request;
  await expect("request: a refusal", () => calls.request(north), 409, true);
  for (const more of [{ tenant: "south" }, { requested_by: { kind: "human", id: "chief" } }, { datasets: {} }, { run_id: "again" }]) {
    await expect(`request: the browser sends ${Object.keys(more)[0]}`, () => calls.request(north, "project-1", more), 400, false);
  }
  await expect("request: a snapshot of somebody else", () => calls.request(north, "project-1", { snapshots: { cash: "foreign" } }), 404, false);
  answer = () => ({ ...good.request, run_id: "00000000-0000-4000-8000-000000000000" });
  await expect("request: an answer about another run", () => calls.request(north), 503, true);
  answer = () => ({ ...good.request, state: "awaiting_person", explanations: [], record: "c".repeat(64) });
  await expect("request: a person decides next", () => calls.request(north), 202, true);
  const first = asked.at(-1)!.rest[0] as Body;
  await calls.request(north);
  if (JSON.stringify(asked.at(-1)!.rest[0]) !== JSON.stringify(first)) wrong.push("request: a retry is another request");
  if (JSON.stringify(first["requested_by"]) !== JSON.stringify({ kind: "human", id: "analyst" })) wrong.push("request: it names another person");

  answer = () => good.appeal;
  await expect("appeal: it is kept", () => calls.appeal(north), 202, true);
  if (JSON.stringify(asked.at(-1)!.rest).includes(secret)) wrong.push("appeal: the statement leaves the product");
  await expect("appeal: about nothing", () => calls.appeal(north, "project-1", { about: [] }), 400, false);
  return wrong;
}
