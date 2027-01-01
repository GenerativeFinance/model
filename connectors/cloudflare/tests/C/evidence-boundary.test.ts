/** Synthetic provider and disk histories. integration: mock */
import assert from "node:assert/strict";
import { copyFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { HistoryArchive } from "../../inventory/archive.ts";
import { evidenceRecord, recheckEvidence } from "../../inventory/evidence.ts";
import { History, MemoryStore } from "../../inventory/history.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { Inventory } from "../../inventory/query.ts";
import { sealSnapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, ACCOUNT_B, adaptersWith, allowAll, demoCloud, EPOCH, fail, find, fixedClock, scan, scopeA } from "./cloud.ts";

const HOUR = 3_600_000;
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const options = { maxAgeMs: HOUR };
const handle = `ref_${"1".repeat(40)}`;
const servingSubjects = [["worker", "worker-a"], ["pages_project", "site-a"]] as const;

test("reverse traversal checks the policy for evidence gaps outside the reached path", async () => {
  const cloud = demoCloud();
  cloud.rows("workers.settings", ACCOUNT_A, "worker-a").push({ type: "d1", name: "NO_DB_TARGET" });
  const { snapshot } = await scan({ cloud });
  const database = find(snapshot, "d1_database");
  const unread = find(snapshot, "binding", "NO_DB_TARGET");
  const decisions: string[] = [];
  const checkedKinds = new Set<string>();
  let hidden = false;
  const inventory = new Inventory({ snapshot, profile: "test", cursorKey: Buffer.alloc(32, 1), clock: fixedClock(), ...options,
    policy: { authorize: ({ ref, kind }) => {
      if (ref !== null) decisions.push(ref);
      if (ref === unread.ref) checkedKinds.add(kind);
      return { allow: !hidden || ref !== unread.ref || kind !== "binding" };
    } },
  });
  const question = { ref: database.ref, direction: "in" } as const;
  const ownGap = (gap: { kind: string; operation: string | null; code: string }): boolean =>
    gap.kind === "d1_database" && gap.operation === "workers.settings" && gap.code === "link_missing";
  const visible = await inventory.traverse(question);
  assert.ok(visible.status === "partial" && visible.gaps.some(ownGap));
  assert.deepEqual([...checkedKinds].sort(), ["binding", "d1_database"]);
  hidden = true;
  decisions.length = 0;
  const limited = await inventory.traverse(question);
  assert.ok(limited.status === "partial" && !limited.gaps.some(ownGap));
  assert.ok(limited.gaps.some(({ code }) => code === "target_hidden"));
  assert.ok(decisions.includes(unread.ref));
  assert.deepEqual(limited.data.visits, visible.data.visits);
  assert.ok(!JSON.stringify(limited).includes(unread.label));
});

test("reopening an older archive cannot reintroduce a revoked serving deployment", async (t) => {
  const dir = mkdtempSync(join(tmpdir(), "inventory-recovery-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, "current.db");
  const backup = join(dir, "backup.db");
  const { snapshot } = await scan();
  const original = new HistoryArchive(path, options);
  original.append(snapshot);
  const oldHead = original.head;
  original.close();
  copyFileSync(path, backup);
  const active = new HistoryArchive(path, { ...options, expectedHead: oldHead });
  t.after(() => active.close());
  const floor = servingSubjects.map(([kind, label]) => {
    const { ref } = find(snapshot, kind, label);
    const serving = snapshot.edges.find((edge) => edge.from === ref && edge.kind === "serves_via")!;
    const subject = { ref: serving.to };
    assert.ok(active.history.servingAt(ref, at(0))?.active.length);
    active.revoke(subject, at(1));
    return { subject, at: at(1) };
  });
  assert.throws(() => new HistoryArchive(backup, { ...options, expectedHead: active.head, floor }), { code: "conflict" });
  const recovered = new HistoryArchive(backup, { ...options, expectedHead: oldHead, floor });
  t.after(() => recovered.close());
  const retained = recovered.history;
  for (const [kind, label] of servingSubjects) {
    const { ref, env } = find(snapshot, kind, label);
    const request = { ref, handle, kind, env };
    assert.equal(retained.stateAt(ref, at(0)).status, "present");
    assert.equal(retained.servingAt(ref, at(0)), null);
    assert.equal(retained.pictureAt(ref, at(0))?.serving, null);
    const record = evidenceRecord(retained, request, at(0));
    assert.deepEqual(record.reasons, ["serving_not_known"]);
    assert.deepEqual(record.serving, { versions: [], newest: null, doubts: ["active_version_unknown"] });
    assert.deepEqual(retained.servingChanges(ref, at(0)), []);
  }
  assert.equal(retained.stateAt(find(snapshot, "d1_database").ref, at(0)).status, "present");
});

test("a fresh parent does not renew the lifetime of carried-forward Worker or Pages deployment evidence", async () => {
  const { snapshot: first } = await scan();
  const { snapshot: fresh } = await scan({ clock: fixedClock(Date.parse(at(2))) });
  const { schema: _schema, digest: _digest, contentDigest: _content, ...body } = fresh;
  const deployments = new Set(["workers.deployments", "pages.deployments"]);
  const carried = sealSnapshot({ ...body, cells: body.cells.map((cell) =>
    deployments.has(cell.operation) ? { ...cell, observedAt: at(0) } : cell) });
  const log = new History({ ...options, store: new MemoryStore() });
  log.append(first);
  log.append(carried);
  for (const [kind, label] of servingSubjects) {
    const { ref, env } = find(first, kind, label);
    const subject = { ref, handle, kind, env };
    const previous = evidenceRecord(log, subject, at(0));
    const state = log.stateAt(ref, at(2));
    assert.ok(state.status === "present" && !state.expired);
    const checked = recheckEvidence(log, previous, subject, at(2));
    assert.equal(checked.holds, false);
    assert.ok(checked.changes.includes("expired"));
    assert.equal(checked.now.observed_at, at(0));
    assert.equal(checked.now.valid_until, at(1));
    assert.deepEqual(checked.now.serving?.versions, []);
    assert.equal(log.servingAt(ref, at(2)), null);
    assert.equal(log.pictureAt(ref, at(2))?.serving, null);
  }
  assert.deepEqual(evidenceRecord(log, { ...find(first, "d1_database"), handle }, at(2)).reasons, []);
});

test("a revoked binding cannot be shown by a historical picture or bridge impact to a visible Worker", async () => {
  const { snapshot } = await scan();
  const log = new History({ ...options, store: new MemoryStore() });
  log.append(snapshot);
  const worker = find(snapshot, "worker");
  const database = find(snapshot, "d1_database");
  const binding = find(snapshot, "binding", "DB");
  assert.ok(log.pictureAt(database.ref, at(0))?.impact.affected.some(({ resource }) => resource.ref === worker.ref));
  log.revoke({ ref: binding.ref }, at(1));
  assert.ok(log.pictureAt(worker.ref, at(0))?.open.needs?.includes("withheld"));
  assert.ok(!log.pictureAt(worker.ref, at(0))?.needs.some((need) => need.binding === binding.label));
  assert.ok(!log.pictureAt(database.ref, at(0))?.impact.affected.some(({ resource }) => resource.ref === worker.ref));
});

test("conflicting and unavailable database observations stay unknown until a scoped complete read proves deletion", async () => {
  const scope = scopeA({ accounts: [...scopeA().accounts, { alias: "acct-b", id: ACCOUNT_B, env: "prod", isolation: "dedicated", zones: [] }] });
  const cloud = demoCloud().list("d1.list", ACCOUNT_B, [{ uuid: "d1-a", name: "db-a" }])
    .list("workers.settings", ACCOUNT_B, [{ type: "d1", name: "DB", database_id: "d1-a" }], "worker-a");
  let { snapshot } = await scan({ cloud, scope });
  const db = (alias: string) => snapshot.nodes.find((node) => node.kind === "d1_database" && node.account === alias && node.label === "db-a")!;
  const local = db("acct-a");
  const other = db("acct-b");
  assert.notEqual(local.ref, other.ref);
  const log = new History({ ...options, store: new MemoryStore() });
  log.append(snapshot);
  const refresh = async (hours: number): Promise<void> => {
    ({ snapshot } = await runIncrement({ scope, clock: fixedClock(Date.parse(at(hours))), policy: allowAll, provider: cloud,
      integration: "mock", base: snapshot, accounts: ["acct-a"] }, adaptersWith()));
    log.append(snapshot);
    const kept = log.stateAt(other.ref, at(hours));
    assert.ok(kept.status === "present" && kept.observedAt === at(0));
    const reverse = log.dependenciesAt(other.ref, at(hours), "in");
    assert.ok(reverse);
    assert.ok(reverse.resources.some(({ resource }) => resource.kind === "worker" && resource.account === "acct-b"));
    assert.ok(reverse.resources.every(({ resource }) => resource.account === "acct-b"));
  };
  cloud.list("d1.list", ACCOUNT_A, [{ uuid: "d1-a", name: "db-a" }, { uuid: "d1-a", name: "conflicting" }]);
  await refresh(1);
  assert.equal(log.stateAt(local.ref, at(1)).status, "unknown");
  assert.ok(snapshot.gaps.some(({ code, account }) => code === "conflict" && account === "acct-a"));
  cloud.fault = (request) => request.operation === "d1.list" ? fail("timeout") : undefined;
  await refresh(2);
  assert.equal(log.stateAt(local.ref, at(2)).status, "unknown");
  cloud.fault = () => undefined;
  cloud.list("d1.list", ACCOUNT_A, []);
  await refresh(3);
  assert.equal(log.stateAt(local.ref, at(3)).status, "absent");
  assert.deepEqual(log.eventsOf(local.ref, at(3)).map(({ event }) => event), ["recorded", "lost", "removed"]);
});

test("coverage checks share the traversal authorization budget when unresolved records dominate the account", async () => {
  const count = 1_003;
  const cloud = demoCloud().list("workers.settings", ACCOUNT_A,
    Array.from({ length: count }, (_, index) => ({ type: "d1", name: `GAP_${index}` })), "worker-a");
  const { snapshot } = await scan({ cloud });
  const database = find(snapshot, "d1_database");
  assert.equal(snapshot.gaps.filter(({ code, kind, operation }) => code === "link_missing" && kind === "d1_database" && operation === "workers.settings").length, count);
  let checks = 0;
  const inventory = new Inventory({ snapshot, profile: "test", cursorKey: Buffer.alloc(32, 1), clock: fixedClock(), ...options,
    policy: { authorize: ({ kind }) => {
      checks += 1;
      return { allow: kind !== "binding" };
    } },
  });
  const result = await inventory.traverse({ ref: database.ref, direction: "in" });
  assert.ok(result.status === "partial" && !result.complete && result.data.visits.length === 0);
  assert.equal(checks, 1_001);
  assert.ok(result.gaps.some(({ code }) => code === "page_limit"));
  assert.ok(result.gaps.some(({ code }) => code === "target_hidden"));
  assert.ok(!result.gaps.some(({ code, operation }) => code === "link_missing" && operation === "workers.settings"));
});
