/** Parts of a product as its repository describes them. Synthetic files, then the product repository when it is there. */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { buildEstate, reach, type ComponentRule, type DependencyRule } from "../../inventory/intent/components.ts";
import type { RepositoryFiles } from "../../inventory/intent/declaration.ts";
import { COMMIT, scan } from "./cloud.ts";
import { COMPONENTS, DEPENDENCIES, ESTATE_COMMIT } from "./gefi/estate.ts";
import { gefiIntent, repositoryAt } from "./gefi/profile.ts";
import { buildIntent } from "../../inventory/intent/build.ts";

const files = (contents: Readonly<Record<string, string>>): RepositoryFiles => ({ commit: COMMIT, paths: Object.keys(contents), read: (path) => contents[path] ?? null });
const TEXT = { "run.yml": "services:\n  api:\n    calls: engine\n  engine:\n    calls: store\n  store:\n" };
const rule = (id: string, extra: Partial<ComponentRule> = {}): ComponentRule => ({ id, category: "service", label: id, state: "local", quotes: [{ path: "run.yml", text: `\n  ${id}:\n` }], ...extra });
const link = (from: string, to: string): DependencyRule => ({ from, to, quotes: [{ path: "run.yml", text: `calls: ${to}` }] });
const empty = buildIntent({ project: "demo", commit: COMMIT, createdAt: "2026-01-01T00:00:00Z", declarations: [], workflows: [], deployTargets: new Map() });
const build = (contents: Readonly<Record<string, string>>, rules = [rule("api"), rule("engine"), rule("store")]) => buildEstate(files(contents), rules, [link("api", "engine"), link("engine", "store")], empty);

test("parts and links carry the line that supports them", () => {
  const estate = build(TEXT);
  assert.deepEqual(estate.components.map((item) => [item.id, item.evidence[0]!.line]), [["api", 2], ["engine", 4], ["store", 6]]);
  assert.deepEqual([estate.plane, estate.unsupported], ["intended", []]);
  assert.deepEqual(reach(estate, "store", "in").map((item) => [item.component.id, item.depth]), [["engine", 1], ["api", 2]]);
  assert.deepEqual(reach(estate, "api", "out").map((item) => item.component.id), ["engine", "store"]);
  assert.throws(() => reach(estate, "none", "in"), { code: "unavailable" });
  assert.equal(build(TEXT).digest, estate.digest);
});

test("a part whose text is gone is reported and not drawn", () => {
  const estate = build({ "run.yml": TEXT["run.yml"].replace("  engine:\n", "  motor:\n") });
  assert.deepEqual(estate.components.map((item) => item.id), ["api", "store"]);
  assert.deepEqual(estate.dependencies, []);
  assert.deepEqual(estate.unsupported.map((item) => [item.subject, item.reason]), [["api -> engine", "endpoint_unsupported"], ["engine", "text_missing"], ["engine -> store", "endpoint_unsupported"]]);
  assert.equal(build({}).unsupported.filter((item) => item.reason === "file_missing").length, 3);
  const bound = build(TEXT, [rule("api", { resource: { kind: "worker", label: "api" } }), rule("engine"), rule("store")]);
  assert.ok(bound.unsupported.some((item) => item.subject === "api" && item.reason === "resource_missing"));
});

test("an estate cannot rest on observations or on another commit", async () => {
  const { snapshot } = await scan({});
  assert.throws(() => buildEstate(files(TEXT), [], [], snapshot), { code: "conflict" });
  assert.throws(() => build(TEXT, [rule("api"), rule("api")]), { code: "conflict" });
  assert.throws(() => build(TEXT, [rule("api", { quotes: [{ path: "none.yml", text: "x" }] }), rule("api")]), { code: "conflict" });
  assert.throws(() => build(TEXT, [rule("api", { quotes: [{ path: "run.yml", text: "\n" }] })]), { code: "invalid" });
  assert.equal(buildEstate(files(TEXT), [rule("api", { quotes: [{ path: "run.yml", text: "calls: store", after: "calls: store" }] })], [], empty).unsupported.length, 1, "a quote is not its own anchor");
  assert.throws(() => buildEstate(files(TEXT), [rule("api", { quotes: [] })], [], empty), { code: "invalid" });
});

const root = process.env["GEFI_REPO"] ?? "";
test("every GeFi part and link is supported at its commit", { skip: root === "" || !existsSync(root) ? "not_run: GEFI_REPO names no clone" : false }, () => {
  const product = repositoryAt(root, ESTATE_COMMIT);
  const intent = gefiIntent(product, "2026-01-01T00:00:00Z");
  const estate = buildEstate(product, COMPONENTS, DEPENDENCIES, intent.snapshot);
  assert.deepEqual([estate.components.length, estate.dependencies.length, estate.unsupported], [33, 29, []]);
  const states = Object.fromEntries([...Map.groupBy(estate.components, (item) => item.state)].map(([state, items]) => [state, items.length]));
  assert.deepEqual(states, { code: 12, declared: 6, placeholder: 1, specified: 6, trial: 3, local: 5 });
  assert.deepEqual([intent.snapshot.nodes.length, intent.snapshot.edges.length, intent.findings.length], [215, 401, 63], "as at the older baseline");
  // What the files do not say: how the hosted site would reach a calculation service.
  assert.deepEqual(reach(estate, "pages-site", "out"), []);
  assert.ok(reach(estate, "platform-database", "in").every((item) => ["local", "code", "trial"].includes(item.component.state)), "nothing deployed by Cloudflare uses PostgreSQL");
  assert.deepEqual(reach(estate, "intel-ingest", "in").map((item) => item.component.id), ["intel-collector", "intel-indexer"]);
});
