/** Replacing an archive after a revocation: what the plan says, what stops it, and what a crash or an old backup does. integration: mock */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmodSync, copyFileSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { gunzipSync } from "node:zlib";
import { HistoryArchive } from "../../inventory/archive.ts";
import { sha256 } from "../../inventory/canonical.ts";
import { planCompaction, stageCompaction, type Authority } from "../../inventory/compaction.ts";
import { InventoryError } from "../../inventory/errors.ts";
import type { Revocation } from "../../inventory/history.ts";
import { runIncrement } from "../../inventory/increment.ts";
import { Inventory } from "../../inventory/query.ts";
import type { Snapshot } from "../../inventory/snapshot.ts";
import { ACCOUNT_A, ACCOUNT_B, adaptersWith, allowAll, demoCloud, EPOCH, fixedClock, scan, scopeA } from "./cloud.ts";

const HOUR = 3_600_000;
const OPTIONS = { maxAgeMs: 24 * HOUR };
const at = (hours: number): string => new Date(EPOCH + hours * HOUR).toISOString();
const both = scopeA({ accounts: [scopeA().accounts[0]!, { alias: "acct-b", id: ACCOUNT_B, env: "prod", isolation: "dedicated", zones: [] }] });
const refused = (code: string) => (error: unknown): boolean => error instanceof InventoryError && error.code === code;

const cloud = demoCloud();
const snapshots: Snapshot[] = [(await scan({ cloud, scope: both, clock: fixedClock() })).snapshot];
for (const hours of [1, 2]) {
  cloud.rows("queues.list", ACCOUNT_A)[0]!["settings"] = { delivery_delay: hours };
  snapshots.push((await runIncrement({ scope: both, provider: cloud, policy: allowAll, clock: fixedClock(EPOCH + hours * HOUR), integration: "mock", base: snapshots.at(-1)!, accounts: ["acct-a"] }, adaptersWith())).snapshot);
}
const inA = (kind: string) => snapshots[0]!.nodes.find((node) => node.account === "acct-a" && node.kind === kind)!.ref;
const [WORKER, QUEUE] = [inA("worker"), inA("queue")];
const B = { subject: { account: "acct-b" }, at: at(3) };
const ONE = { subject: { ref: WORKER }, at: at(3) };

function place(t: TestContext): { readonly path: string; readonly directory: string } {
  const dir = mkdtempSync(join(tmpdir(), "compaction-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const directory = join(dir, "staging");
  mkdirSync(directory, { mode: 0o700 });
  return { path: join(dir, "history.sqlite"), directory };
}
function filled(t: TestContext, path: string, floor: readonly Revocation[] = []): HistoryArchive {
  const archive = new HistoryArchive(path, { ...OPTIONS, floor });
  for (const snapshot of snapshots) archive.append(snapshot);
  t.after(() => archive.close());
  return archive;
}
const authority = (floor: readonly Revocation[], change: Partial<Authority> = {}): Authority => ({ scopeRevision: "scope-1", retention: { revision: "policy-1", holds: [] }, floor, checkpoints: [], ...change });
function contentOf(path: string): string {
  // An open archive locks its file.
  const copy = `${path}.read`;
  copyFileSync(path, copy);
  const db = new DatabaseSync(copy, { readOnly: true });
  const parts = db.prepare("SELECT data FROM parts").all().map((row) => gunzipSync(row["data"] as Uint8Array).toString("utf8"));
  const rest = [...db.prepare("SELECT manifest AS t FROM snapshots").all(), ...db.prepare("SELECT entry AS t FROM journal").all()].map((row) => String(row["t"]));
  db.close();
  rmSync(copy);
  return [...parts, ...rest].join("\n");
}
/** Everything a caller can ask of a history about the resources that stay. */
function answers(archive: HistoryArchive, refs: readonly string[]): unknown {
  const { history } = archive;
  return refs.flatMap((ref) => [0, 1, 2, 30].map((hours) => {
    const { basis: _basis, ...state } = history.stateAt(ref, at(hours));
    return [state, history.eventsOf(ref, at(hours)), history.revisionOf(ref, at(hours)), history.dependenciesAt(ref, at(hours), "out")?.resources ?? null];
  }));
}
test("what stays answers as before, and what is revoked is in no answer, count, search or byte of the new file", (t) => {
  const { path, directory } = place(t);
  const floor = [B, ONE];
  const archive = filled(t, path, floor);
  const original = sha256(readFileSync(path));
  const plan = planCompaction(archive, authority(floor), at(4));
  assert.equal(plan.state, "ready");
  assert.deepEqual(Object.values(plan.parts).map((part) => part.count), [0, 3, 1, 0], "three states of the first account are written anew, the second goes");
  assert.ok(!/ref_|acct-/u.test(JSON.stringify(plan)), "the plan names nothing");

  const { path: file, receipt } = stageCompaction(archive, plan, { directory, basis: "ticket 1", authority: () => authority(floor) });
  assert.deepEqual([receipt.compared.versions, receipt.erasures.length, receipt.integration], [3, 2, "mock"]);
  assert.equal(sha256(readFileSync(path)), original, "the archive in use was not touched");
  assert.deepEqual(readdirSync(directory), [`${plan.digest}.sqlite`]);

  const covered = new Set([...archive.history.coveredBy(B.subject), ...archive.history.coveredBy(ONE.subject)]);
  const stays = snapshots[0]!.nodes.filter((node) => !covered.has(node.ref));
  assert.ok(covered.size > 3 && stays.length > 10);
  const candidate = new HistoryArchive(file, { ...OPTIONS, expectedHead: receipt.head, floor });
  t.after(() => candidate.close());
  assert.deepEqual(answers(candidate, stays.map((node) => node.ref)), answers(archive, stays.map((node) => node.ref)));
  const left = contentOf(file);
  for (const ref of covered) {
    assert.ok(ref === WORKER || !left.includes(ref));
    assert.equal(candidate.history.stateAt(ref, at(1)).status, "not_recorded");
  }
  const shown = candidate.history.searchAt("", at(2), { limit: 10_000 }).matches;
  assert.deepEqual(shown, archive.history.searchAt("", at(2), { limit: 10_000 }).matches);
  assert.equal(shown.length, [...candidate.snapshots()].at(-1)!.nodes.length, "nothing is left that an answer has to hide");
});

test("a cursor from before does not open a page of the new file", async (t) => {
  const { path, directory } = place(t);
  const archive = filled(t, path, [B]);
  const { path: file } = stageCompaction(archive, planCompaction(archive, authority([B]), at(4)), { directory, basis: "ticket 1", authority: () => authority([B]) });
  const candidate = new HistoryArchive(file, { ...OPTIONS, floor: [B] });
  t.after(() => candidate.close());
  const query = (from: HistoryArchive) => new Inventory({ snapshot: [...from.snapshots()].at(-1)!, profile: "analyst", policy: allowAll, clock: fixedClock(EPOCH + 2 * HOUR), maxAgeMs: OPTIONS.maxAgeMs, cursorKey: new Uint8Array(32).fill(1) });
  const request = { kind: "binding", limit: 1 } as const;
  const first = await query(archive).list(request);
  assert.ok(first.status !== "error" && first.nextCursor !== null);
  const next = { ...request, cursor: first.nextCursor };
  assert.notEqual((await query(archive).list(next)).status, "error");
  assert.deepEqual(await query(candidate).list(next), { status: "error", error: { code: "invalid" } });
});

test("only a part that holds something revoked changes", (t) => {
  const { path, directory } = place(t);
  const archive = filled(t, path, [B]);
  const plan = planCompaction(archive, authority([B]), at(4));
  assert.deepEqual([plan.parts.keep.count, plan.parts.rewrite.count, plan.parts.remove.count], [3, 0, 1]);
  const { receipt } = stageCompaction(archive, plan, { directory, basis: "ticket 1", authority: () => authority([B]) });
  assert.ok(receipt.bytes.after > 0 && receipt.not_done.length === 3);
  const nothing = planCompaction(filled(t, join(directory, "..", "other.sqlite")), authority([]), at(4));
  assert.equal(nothing.state, "nothing_to_do");
});

test("a hold, an open checkpoint or missing authority blocks it", (t) => {
  const { path, directory } = place(t);
  const archive = filled(t, path, [B]);
  const hold = (until: string | null): Partial<Authority> => ({ retention: { revision: "policy-1", holds: [{ subject: B.subject, until }] } });
  const last = archive.history.versions.at(-1)!;
  const cases: readonly (readonly [Partial<Authority>, string])[] = [[hold(null), "retention_hold"], [hold(at(5)), "retention_hold"], [{ checkpoints: [last.chain] }, "checkpoint"], [{ checkpoints: [last.digest] }, "checkpoint"]];
  for (const [change, reason] of cases) {
    const rules = authority([B], change);
    const plan = planCompaction(archive, rules, at(4));
    assert.deepEqual([plan.state, plan.blockers.map((item) => item.reason)], ["blocked", [reason]]);
    assert.throws(() => stageCompaction(archive, plan, { directory, basis: "ticket 1", authority: () => rules }), refused("conflict"));
  }
  assert.equal(planCompaction(archive, authority([B], hold(at(4))), at(4)).state, "ready", "a hold that ended does not block");
  const { retention: _retention, ...without } = authority([B]);
  for (const broken of [undefined, {}, without, authority([B], { scopeRevision: "" })]) assert.throws(() => planCompaction(archive, broken as never, at(4)), refused("denied"));
  assert.throws(() => planCompaction(archive, authority([B], hold("soon")), at(4)), refused("invalid"));
  assert.deepEqual(readdirSync(directory), []);
});

test("the revocations of the archive and of the host have to be the same", (t) => {
  const { path } = place(t);
  const archive = filled(t, path, [B]);
  assert.throws(() => planCompaction(archive, authority([B, ONE]), at(4)), refused("conflict"), "the archive lacks one");
  assert.throws(() => planCompaction(archive, authority([]), at(4)), refused("conflict"), "a restored backup would show it again");
});

test("a plan is for one state of the archive and of the decisions, and is carried out once", (t) => {
  const { path, directory } = place(t);
  const archive = filled(t, path, [B]);
  const plan = planCompaction(archive, authority([B]), at(4));
  const run = (rules: () => Authority, made = plan) => stageCompaction(archive, made, { directory, basis: "ticket 1", authority: rules });
  for (const change of [{ scopeRevision: "scope-2" }, { retention: { revision: "policy-2", holds: [] } }]) assert.throws(() => run(() => authority([B], change)), refused("stale"));
  assert.throws(() => run(() => authority([B]), { ...plan, digest: "0".repeat(64) }), refused("stale"));
  // Decisions that change while the file is written.
  for (const later of [authority([B], { scopeRevision: "scope-2" }), authority([B], { retention: { revision: "policy-1", holds: [{ subject: B.subject, until: null }] } })]) {
    let calls = 0;
    assert.throws(() => run(() => ((calls += 1) < 3 ? authority([B]) : later)), refused("stale"));
    assert.equal(calls, 3);
  }
  let calls = 0;
  assert.throws(() => run(() => ((calls += 1) === 1 ? authority([B]) : authority([B, ONE]))), refused("stale"));
  assert.deepEqual(readdirSync(directory), []);
  run(() => authority([B]));
  assert.throws(() => run(() => authority([B])), refused("conflict"), "the same plan again");
  archive.assign({ resource: QUEUE, owner: "team-a", basis: "review 1", validFrom: at(0), recordedAt: at(4) });
  assert.throws(() => run(() => authority([B])), refused("stale"), "the head moved");
});

test("the candidate is written only to a private directory of its own", (t) => {
  const { path, directory } = place(t);
  const archive = filled(t, path, [B]);
  const plan = planCompaction(archive, authority([B]), at(4));
  const run = (where: string) => () => stageCompaction(archive, plan, { directory: where, basis: "ticket 1", authority: () => authority([B]) });
  assert.throws(run(join(directory, "..")), refused("invalid"), "next to the archive");
  assert.throws(run(join(directory, "none")), refused("invalid"));
  chmodSync(directory, 0o755);
  assert.throws(run(directory), refused("invalid"));
  chmodSync(directory, 0o700);
  assert.throws(() => stageCompaction(archive, plan, { directory, basis: " ", authority: () => authority([B]) }), refused("invalid"));
  assert.deepEqual(readdirSync(directory), []);
});

test("a killed run leaves the archive readable and publishes nothing, and the next run finishes", (t) => {
  const { path, directory } = place(t);
  const first = filled(t, path, [B]);
  const plan = planCompaction(first, authority([B]), at(4));
  const { head } = first;
  first.close();
  writeFileSync(join(directory, "..", "plan.json"), JSON.stringify(plan));
  for (const step of [2, 3]) {
    const script = `
      import { readFileSync } from "node:fs";
      import { HistoryArchive } from ${JSON.stringify(new URL("../../inventory/archive.ts", import.meta.url).href)};
      import { stageCompaction } from ${JSON.stringify(new URL("../../inventory/compaction.ts", import.meta.url).href)};
      const archive = new HistoryArchive(${JSON.stringify(path)}, ${JSON.stringify(OPTIONS)});
      let calls = 0;
      const authority = () => { if ((calls += 1) === ${step}) process.kill(process.pid, "SIGKILL"); return ${JSON.stringify(authority([B]))}; };
      stageCompaction(archive, JSON.parse(readFileSync(${JSON.stringify(join(directory, "..", "plan.json"))}, "utf8")), { directory: ${JSON.stringify(directory)}, basis: "ticket 1", authority });`;
    const child = spawnSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8", timeout: 30_000 });
    assert.equal(child.signal, "SIGKILL", child.stderr);
    const left = readdirSync(directory);
    assert.ok(left.length > 0 && left.every((name) => name.includes(".partial")), "nothing has the name of a candidate");
    new HistoryArchive(path, { ...OPTIONS, expectedHead: head }).close();
  }
  writeFileSync(join(directory, `${plan.digest}.sqlite.partial-journal`), "left over");
  const archive = new HistoryArchive(path, OPTIONS);
  t.after(() => archive.close());
  stageCompaction(archive, plan, { directory, basis: "ticket 1", authority: () => authority([B]) });
  assert.deepEqual(readdirSync(directory), [`${plan.digest}.sqlite`]);
});

test("a reader with the old head and a backup from before both meet the current revocations", (t) => {
  const { path, directory } = place(t);
  const archive = filled(t, path);
  archive.close();
  const backup = `${path}.backup`;
  copyFileSync(path, backup);
  const known = new HistoryArchive(path, { ...OPTIONS, floor: [B] });
  t.after(() => known.close());
  const { path: file, receipt } = stageCompaction(known, planCompaction(known, authority([B]), at(4)), { directory, basis: "ticket 1", authority: () => authority([B]) });
  assert.throws(() => new HistoryArchive(file, { ...OPTIONS, expectedHead: known.head }), refused("conflict"), "a reader that noted the old head");

  const other = snapshots[0]!.nodes.find((node) => node.account === "acct-b")!;
  const bare = new HistoryArchive(backup, OPTIONS);
  assert.equal(bare.history.stateAt(other.ref, at(1)).status, "present", "denied control: without the floor a backup shows it");
  bare.close();
  const restored = new HistoryArchive(backup, { ...OPTIONS, floor: [B] });
  assert.equal(restored.history.stateAt(other.ref, at(1)).status, "not_recorded");
  assert.ok(!restored.history.searchAt("", at(2), { limit: 10_000 }).matches.some((item) => item.account === "acct-b"));
  restored.close();
  const later = new HistoryArchive(backup, OPTIONS);
  assert.ok(later.history.isRevoked(B.subject), "it was written into the backup, so the next start knows it");
  // Somebody restored it in this copy, later than the revocation in force. Nobody can say which is right.
  later.restore(B.subject, at(9));
  later.close();
  assert.throws(() => new HistoryArchive(backup, { ...OPTIONS, floor: [B] }), refused("conflict"));
  new HistoryArchive(file, { ...OPTIONS, expectedHead: receipt.head, floor: [B] }).close();
});

test("a backup adopts newer authority and cached readers end with the archive handle", (t) => {
  const { path } = place(t);
  const old = filled(t, path);
  const other = snapshots[0]!.nodes.find((node) => node.account === "acct-b")!;
  const cached = old.history.stateAt;
  const cachedOwner = old.ownership.ownerAt;
  assert.equal(cached(other.ref, at(1)).status, "present");
  assert.ok(!("restore" in old.history));
  old.revoke(B.subject, at(2));
  assert.equal(cached(other.ref, at(1)).status, "not_recorded");
  old.close();
  assert.throws(() => cached(other.ref, at(1)), refused("unavailable"));
  assert.throws(() => cachedOwner(other.ref, at(1)), refused("unavailable"));

  const opened = new HistoryArchive(path, { ...OPTIONS, floor: [B] });
  t.after(() => opened.close());
  assert.deepEqual(opened.history.revocations, [B]);
  assert.equal(opened.history.stateAt(other.ref, at(1)).status, "not_recorded");
  assert.throws(() => opened.restore(B.subject, at(5)), refused("conflict"));
  assert.throws(() => planCompaction(opened, authority([{ ...B, at: at(2) }]), at(4)), refused("conflict"));
  assert.equal(planCompaction(opened, authority([B]), at(4)).state, "ready");

  opened.close();
  const cleared = new HistoryArchive(path, OPTIONS);
  t.after(() => cleared.close());
  cleared.restore(B.subject, at(5));
  assert.equal(cleared.history.isRevoked(B.subject), false);
});

test("a part or snapshot that nothing accounts for, or a changed manifest, stops the plan", (t) => {
  const { path } = place(t);
  filled(t, path, [B]).close();
  const cases: readonly (readonly [string, string])[] = [
    ["INSERT INTO parts SELECT 'f' || substr(digest, 2), data FROM parts LIMIT 1", "conflict"],
    ["INSERT INTO snapshots SELECT 'zz', manifest FROM snapshots LIMIT 1", "conflict"],
    ["UPDATE snapshots SET manifest = replace(manifest, 'policy-1', 'policy-9')", "conflict"],
    ["DELETE FROM parts WHERE digest = (SELECT min(digest) FROM parts)", "unavailable"],
    ["UPDATE snapshots SET manifest = replace(manifest, 'cf-discovery.archive/1', 'cf-discovery.archive/2')", "invalid"],
    ["PRAGMA user_version = 2", "invalid"],
  ];
  for (const [index, [sql, code]] of cases.entries()) {
    const copy = `${path}.${index}`;
    copyFileSync(path, copy);
    const db = new DatabaseSync(copy);
    db.exec(sql);
    db.close();
    assert.throws(() => {
      const archive = new HistoryArchive(copy, OPTIONS);
      t.after(() => archive.close());
      planCompaction(archive, authority([B]), at(4));
    }, refused(code), sql);
  }
});
