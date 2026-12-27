/**
 * One invented account, three converters. The canonical one gives exactly what the fixture says, for two scopes. Every
 * difference of an own converter is written down with its reason, so a new one fails here. A consumer that has changed to
 * the canonical one may only be stricter. integration: mock
 */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { shortfalls } from "../../inventory/coverage.ts";
import { refFor } from "../../inventory/identity.ts";
import type { Snapshot as Inventory } from "../../inventory/snapshot.ts";
import { assess } from "../../posture/assess.ts";
import { fromInventory } from "../../posture/from-inventory.ts";
import { conclusion, unavailable } from "../../posture/unavailable.ts";
import { seeded, shuffled } from "../C/cloud.ts";
import { type Difference, difference, type Edit, FILE, findings, fixture, handlesOf, inventoryOf, passes, policyOf, run, STATE, type Who, worldOf } from "./parity/run.ts";
import { NOW } from "./world.ts";

const OTHERS = (["inventory", "mcp"] as const).filter((who) => STATE[who] === "own");
const SCOPES = Object.keys(fixture.scopes);

test("the fixture is the published one, and holds every group for two scopes", () => {
  assert.equal(createHash("sha256").update(readFileSync(FILE)).digest("hex"), "1461a3b0a766d09ad8e40f46ff56cc4dd64b434091f8f18136e66e88fc7bcd05", "a changed fixture gets a new digest here and in notes/B/security.md");
  assert.equal(fixture.contract, "gefi.cloudflare.posture-parity.v1");
  assert.deepEqual([...new Set(fixture.cases.map((c) => c.group))], ["full", "partial", "denied", "revoked", "stale"]);
  assert.equal(new Set(fixture.cases.map((c) => c.name)).size, fixture.cases.length);
  assert.equal(SCOPES.length, 2);
});

test("the canonical converter gives exactly the labelled findings, omissions and coverage, in both scopes", async (t) => {
  for (const name of SCOPES) {
    const w = worldOf(name);
    const { domain } = fixture.scopes[name]!;
    for (const c of fixture.cases) {
      const r = run("canonical", w, await inventoryOf(w, c.edits), c.edits);
      const at = `${name}: ${c.name}`;
      assert.equal(r.refused, c.refused ?? null, at);
      assert.deepEqual(findings(r, domain), c.findings, at);
      assert.deepEqual(r.omitted, c.omitted, at);
      if (!r.snapshot || !r.assessment) continue;
      assert.deepEqual(r.assessment.coverage.sections, { ...fixture.coverage, ...c.coverage }, at);
      // No finding never means that everything is well, because this inventory always leaves something open.
      assert.notEqual(conclusion(r.assessment, unavailable(r.snapshot)).state, "clean", at);
    }
  }
  t.diagnostic(`cases=${fixture.cases.length} scopes=${SCOPES.length} labels=author independent_labels=not_run`);
});

test("each difference of the other converters is known, and has a disposition", async (t) => {
  const count: Record<string, number> = {};
  for (const name of SCOPES) {
    const w = worldOf(name);
    const { domain } = fixture.scopes[name]!;
    for (const c of fixture.cases) {
      const inventory = await inventoryOf(w, c.edits);
      const canonical = run("canonical", w, inventory, c.edits);
      for (const who of OTHERS) {
        const at = `${name}: ${who}: ${c.name}`;
        const other = run(who, w, inventory, c.edits);
        const { disposition, why, ...known }: Partial<Omit<Difference, "disposition">> & { readonly disposition: string } = c.differences[who] ?? { disposition: "equivalent" };
        assert.deepEqual(difference(canonical, other, domain) ?? {}, known, at);
        count[`${who} ${disposition}`] = (count[`${who} ${disposition}`] ?? 0) + 1;
        if (disposition === "defect" || disposition === "equivalent") continue;
        // Stricter is only what leaves the rule open. A lost finding under a passing rule would be a wrong pass.
        assert.ok(why && !known.looser && !known.extra, at);
        for (const lost of known.lost ?? []) assert.ok(!passes(other).has(lost.split(" ")[0]!), `${at}: ${lost}`);
      }
    }
  }
  t.diagnostic(`inventory: ${STATE.inventory}, mcp: ${STATE.mcp}`);
  t.diagnostic(Object.entries(count).sort().map(([k, n]) => `${k}=${n}`).join(" "));
});

test("a consumer that uses the canonical converter only tightens it", { skip: STATE.mcp !== "canonical" && "mcp/evidence.ts still has a converter of its own" }, async (t) => {
  let stricter = 0;
  for (const name of SCOPES) {
    const w = worldOf(name);
    for (const c of fixture.cases) {
      const inventory = await inventoryOf(w, c.edits);
      const [canonical, other] = [run("canonical", w, inventory, c.edits), run("mcp", w, inventory, c.edits)];
      const at = `${name}: ${c.name}`;
      if (other.refused !== null) { stricter++; continue; } // It gives nothing at all, so nothing is clean.
      assert.equal(canonical.refused, null, at);
      const found = difference(canonical, other, fixture.scopes[name]!.domain);
      assert.deepEqual([found?.lost ?? [], found?.looser ?? []], [[], []], at);
      assert.deepEqual(other.omitted, canonical.omitted, at);
      if (c.group === "full" && c.findings.length === 0) assert.deepEqual(found?.extra ?? [], [], `${at}: a false alarm`);
      if (found !== null) stricter++;
    }
  }
  t.diagnostic(`stricter in ${stricter} of ${fixture.cases.length * SCOPES.length}`);
});

test("nothing of one scope is in the report of the other, not even in what was left out", async () => {
  const [one, two] = [worldOf("one"), worldOf("two")];
  const ids = (w: typeof one): string[] => [...w.profile.resources.map((r) => r.id), ...handlesOf(w).map((h) => h.ref)];
  // An account that both use: every list of the first scope also holds the resources of the second one.
  const theirs = (kind: string, alias = kind): string => two.profile.resources.find((r) => r.alias === `${alias}-a`)!.id;
  const edits: Edit[] = [
    { do: "add", list: "d1.list", at: "account", rows: [{ uuid: theirs("d1"), name: "main", jurisdiction: "default" }] }, { do: "add", list: "kv.list", at: "account", rows: [{ id: theirs("kv"), title: "cache" }] },
    { do: "add", list: "r2.list", at: "account", rows: [{ name: theirs("r2"), jurisdiction: "default" }] }, { do: "add", list: "workers.list", at: "account", rows: [{ id: theirs("worker") }] },
    { do: "add", list: "workers.settings", at: "account", parent: theirs("worker"), rows: [{ type: "d1", name: "THEIR_DB", database_id: theirs("d1") }] },
    { do: "add", list: "workers.settings", at: "account", parent: "$worker-a", rows: [{ type: "d1", name: "DB2", database_id: theirs("d1") }] },
  ];
  const inventory = await inventoryOf(one, edits);
  for (const who of ["canonical", ...(["inventory", "mcp"] as const).filter((other) => STATE[other] !== "absent")] as Who[]) {
    const r = run(who, one, inventory, edits);
    const text = JSON.stringify([r, r.snapshot && unavailable(r.snapshot)]);
    for (const secret of [...ids(two), "THEIR_DB", ...one.profile.resources.map((p) => p.id), one.profile.account.id, one.profile.zones[0]!.id]) assert.ok(!text.includes(secret), `${who}: ${secret}`);
    assert.ok(findings(r, "example.com").includes("worker-bindings DB2#foreign critical"), `${who}: a binding to it is still seen`);
    assert.ok(r.omitted.includes(who === "canonical" || STATE[who] === "canonical" ? "storage not_in_profile 3" : "storage 3"), `${who}: ${r.omitted.join()}`);
  }
  assert.equal(run("canonical", two, inventory, edits).refused, "profile_conflict", "the other project cannot use this scan");
});

test("the order in which things were listed changes nothing, and equal names stay apart", async () => {
  const w = worldOf("one");
  const edits: Edit[] = [
    { do: "add", list: "d1.list", at: "account", rows: [{ uuid: "other-db", name: "main", jurisdiction: "default" }] },
    { do: "add", list: "dns.list", at: "zone", rows: [{ id: "rec-2", type: "A", name: "app.{domain}", content: "203.0.113.4", proxied: false }, { id: "rec-3", type: "A", name: "app.{domain}", content: "203.0.113.5", proxied: null }] },
    { do: "set", list: "access.policies", at: "account", row: 0, with: { include: [{ everyone: {} }, { group: { id: "g" } }] } },
  ];
  const inventory = await inventoryOf(w, edits);
  const rules = { verifySnapshot: (v: unknown) => v as Inventory, shortfalls, refFor };
  const answer = (i: Inventory) => {
    const { snapshot, source } = fromInventory(w.profile, w.references, w.names, i, rules);
    const a = assess(w.profile, w.references, snapshot, policyOf(w, edits), NOW + 60);
    return [a.findings.map((f) => [f.id, f.severity, f.observed]), a.judgments.map((j) => [j.rule, j.state, j.unknown]), source.omitted];
  };
  const expected = answer(inventory);
  assert.ok((expected[0] as unknown[]).length > 0);
  assert.ok(!JSON.stringify(expected).includes("regional-isolation jurisdiction high"), "the other database of that name is not ours");
  for (let seed = 1; seed <= 20; seed++) {
    const next = seeded(seed);
    const mixed = { ...inventory, nodes: shuffled(inventory.nodes, next), edges: shuffled(inventory.edges, next), cells: shuffled(inventory.cells, next), gaps: shuffled(inventory.gaps, next) };
    assert.deepEqual(answer(mixed as Inventory), expected, `seed ${seed}`);
  }
});

test("no value that was taken away can turn into a pass", async () => {
  const w = worldOf("one");
  const edits: Edit[] = [{ do: "ruleset", at: "zone", phase: "http_request_firewall_custom", rules: [{ action: "block" }, { action: "skip" }] }, { do: "add", list: "dns.list", at: "zone", rows: [{ id: "rec-2", type: "A", name: "api.{domain}", content: "203.0.113.4", proxied: false }] }, { do: "expect", with: { waf_hosts: ["app.{domain}"] } }];
  const inventory = await inventoryOf(w, edits);
  const rules = { verifySnapshot: (v: unknown) => v as Inventory, shortfalls, refFor };
  const judge = (i: unknown) => assess(w.profile, w.references, fromInventory(w.profile, w.references, w.names, i, rules).snapshot, policyOf(w, edits), NOW + 60);
  const before = new Map(judge(inventory).judgments.map((j) => [j.rule, j.state]));
  let tried = 0;
  for (const [n, node] of inventory.nodes.entries()) for (const key of Object.keys(node.attrs)) for (const value of [undefined, null, "unheard-of", 7, []]) {
    const copy = structuredClone(inventory) as any;
    if (value === undefined) delete copy.nodes[n].attrs[key]; else copy.nodes[n].attrs[key] = value;
    tried++;
    let after;
    try { after = judge(copy); } catch { continue; } // Refused as a whole.
    for (const j of after.judgments) if (j.state === "pass") assert.equal(before.get(j.rule), "pass", `${node.kind}.${key} = ${JSON.stringify(value)}: ${j.rule}`);
  }
  assert.ok(tried > 200, String(tried));
});
