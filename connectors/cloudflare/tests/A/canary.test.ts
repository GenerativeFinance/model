/** Limits of a canary over several clients, processes and restarts. No request leaves the machine. */
import assert from "node:assert/strict";
import { execFile, fork } from "node:child_process";
import { chmodSync, mkdtempSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { mock, test } from "node:test";
import type { TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import { createConnector, digest, preflight, REGISTRY_DIGEST, RemoteReads } from "../../index.ts";
import type { CanaryKey, CanaryLedger, NetworkPort, ProviderResponse, Result } from "../../index.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, ManualClock, ok, respond, WORKER_SETTINGS } from "../../testing.ts";
import { SqliteCanaryLedger } from "../../transport/canary-store.ts";
import template from "../../architecture/canary.template.json" with { type: "json" };

const config = (requests = 3, over: object = {}) => ({
  ...template, enabled: true, account_id: ACCOUNT_ID,
  authorization: { ref: "approval-canary", approved_by: "human-a", starts_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T01:00:00Z" },
  operations: ["accounts.tokens.verify", "workers.settings.get"], limits: { ...template.limits, requests, retries_per_call: 4 }, ...over,
});
const keyOf = (raw: object): CanaryKey => ({ ref: "approval-canary", config: digest(raw as never), registry: REGISTRY_DIGEST, integration: "mock" });
const yes = () => true;
const reason = (result: Result) => (result.status === "error" ? result.error.reason : result.status);
const refusal = JSON.stringify({ success: false, errors: [], messages: [], result: null });

function file(t: TestContext): string {
  const folder = mkdtempSync(join(tmpdir(), "canary-"));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  return join(folder, "ledger.db");
}
function opened(t: TestContext, path: string): SqliteCanaryLedger {
  const ledger = new SqliteCanaryLedger(path);
  t.after(() => { try { ledger.close(); } catch { /* closed by the test */ } });
  return ledger;
}
type Reply = () => ProviderResponse | "hang";
function client(ledger: CanaryLedger, raw: object = config(), reply: Reply = () => ok(WORKER_SETTINGS), clock = new ManualClock(1_500)) {
  let sent = 0;
  let credentials = 0;
  const network: NetworkPort = { integration: "mock", fetch: async () => { sent += 1; const answer = reply(); return answer === "hang" ? new Promise<never>(() => {}) : answer; } };
  const remote = new RemoteReads(raw, network, clock, ledger);
  const ports = demoPorts(remote, { credentials: { headersFor: async () => { credentials += 1; return { authorization: "Bearer synthetic-token-0123456789" }; } } });
  const run = async (signal?: AbortSignal) => reason(await createConnector({ clock, remote }).invoke(
    demoContext(), { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } }, ports, signal));
  return { remote, run, clock, look: () => preflight(raw, { remote }, ports, clock), sent: () => sent, credentials: () => credentials };
}

test("a limit of three holds over two clients, retries and a restart", async (t) => {
  const fetched = mock.method(globalThis, "fetch", async () => { throw new Error("must not run"); });
  t.after(() => fetched.mock.restore());
  const path = file(t);
  const first = opened(t, path);
  first.open(config(), "mock", yes);
  const [a, b] = [client(first, config(), () => respond(503, "")), client(opened(t, path))];
  assert.equal(await b.run(), "ok");
  assert.equal(await a.run(), "budget_exhausted", "one call would send three requests, and two are left");
  assert.equal(a.sent() + b.sent(), 3);
  first.close();
  const later = client(opened(t, path));
  assert.equal(await later.run(), "budget_exhausted");
  assert.deepEqual([later.sent(), later.credentials()], [0, 0]);
  assert.deepEqual(later.remote.evidence.requests.map((each) => [each.reservation, each.status]), [[1, 200], [2, 503], [3, 503]]);
  assert.deepEqual([later.look().ready, later.look().requests_left, later.look().operations.allowed], [false, 0, []]);
  assert.equal(fetched.mock.callCount(), 0);
});

test("pagination and a restarted client share the same reservation cap", async (t) => {
  const path = file(t);
  const raw = config(3, { operations: ["workers.settings.get", "d1.databases.list"] });
  const first = opened(t, path);
  first.open(raw, "mock", yes);
  assert.equal(await client(first, raw).run(), "ok");
  const ledger = opened(t, path);
  const pages: number[] = [];
  const clock = new ManualClock();
  const remote = new RemoteReads(raw, {
    integration: "mock",
    fetch: async (url) => {
      const page = Number(new URL(url).searchParams.get("page") ?? 1);
      pages.push(page);
      return ok([{ uuid: `00000000-0000-4000-8000-${String(page).padStart(12, "0")}` }], { total_count: 4 });
    },
  }, clock, ledger);
  const ports = demoPorts(remote, { credentials: { headersFor: async () => ({ authorization: "Bearer synthetic-token" }) } });
  const listed = await createConnector({ clock, remote }).invoke(
    demoContext(), { tool: "cf_list", input: { ...common(), kind: "d1_database", page: { limit: 5 } } }, ports);
  assert.notEqual(listed.status, "error");
  if (listed.status === "error") throw new Error(listed.error.reason);
  assert.ok(listed.coverage.gaps.includes("later_pages_missing"));
  assert.deepEqual(pages, [1, 2]);
  assert.deepEqual(remote.evidence.requests.map(({ reservation, operation, status }) => [reservation, operation, status]), [
    [1, "workers.settings.get", 200], [2, "d1.databases.list", 200], [3, "d1.databases.list", 200],
  ]);
  first.close();
  ledger.close();
  const restarted = client(opened(t, path), raw);
  assert.deepEqual([await restarted.run(), restarted.sent(), restarted.credentials()], ["budget_exhausted", 0, 0]);
});

test("nothing is sent without an authorization that the host has confirmed", async (t) => {
  const ledger = opened(t, file(t));
  const refused = async (raw: object, expected: string) => {
    const c = client(ledger, raw);
    assert.equal(await c.run(), expected);
    assert.deepEqual([c.sent(), c.credentials(), c.look().ready, c.look().requests_left], [0, 0, false, null]);
  };
  await refused(config(), "approval_required");
  for (const [raw, approved] of [[config(), () => false], [config(), () => "yes" as never], [config(3, { enabled: false }), yes], [{}, yes]] as const) {
    assert.throws(() => ledger.open(raw, "mock", approved), { reason: "approval_required" });
  }
  await refused(config(), "approval_required");
  ledger.open(config(), "mock", (authorization, seen) => authorization.approved_by === "human-a" && seen === digest(config() as never));
  assert.equal(await client(ledger).run(), "ok");
});

test("the same reference for something else gives no new count", async (t) => {
  const ledger = opened(t, file(t));
  ledger.open(config(1), "mock", yes);
  assert.equal(await client(ledger, config(1)).run(), "ok");
  ledger.open(config(1), "mock", yes); // the same document again changes nothing
  assert.equal(await client(ledger, config(1)).run(), "budget_exhausted");
  for (const other of [config(500), config(1, { zone_ids: ["e".repeat(32)] }), config(1, { operations: ["workers.settings.get"] })]) {
    assert.throws(() => ledger.open(other, "mock", yes), { reason: "approval_mismatch" });
    const c = client(ledger, other);
    assert.deepEqual([await c.run(), c.sent(), c.look().findings.some((each) => each.code === "ledger_refuses")], ["approval_mismatch", 0, true]);
  }
  assert.throws(() => ledger.open(config(1), "live", yes), { reason: "approval_mismatch" }, "a rehearsal and a real canary do not share a count");
  assert.throws(() => ledger.usage({ ...keyOf(config(1)), registry: "0".repeat(64) }), { reason: "approval_mismatch" });
});

test("what ends a canary ends it for every client", async (t) => {
  for (const [status, expected, others] of [[401, "provider_unauthenticated", "provider_unauthenticated"], [302, "provider_schema_changed", "provider_schema_changed"], [403, "provider_forbidden", "provider_forbidden"]] as const) {
    const path = file(t);
    const ledger = opened(t, path);
    ledger.open(config(), "mock", yes);
    assert.equal(await client(ledger, config(), () => respond(status, refusal)).run(), expected);
    const second = client(opened(t, path));
    assert.deepEqual([await second.run(), second.sent(), second.credentials()], [others, 0, 0]);
  }
  const ledger = opened(t, file(t));
  ledger.open(config(), "mock", yes);
  const c = client(ledger);
  assert.equal(await c.run(), "ok");
  ledger.revoke("approval-canary");
  assert.deepEqual([await c.run(), c.sent(), c.remote.evidence.stopped], ["scope_revoked", 1, "scope_revoked"]);
});

test("a request that was cancelled or lost counts", async (t) => {
  const path = file(t);
  const ledger = opened(t, path);
  ledger.open(config(1), "mock", yes);
  const stop = new AbortController();
  const c = client(ledger, config(1), () => { queueMicrotask(() => stop.abort()); return "hang"; });
  assert.equal(await c.run(stop.signal), "cancelled");
  const after = client(opened(t, path), config(1));
  assert.deepEqual([await after.run(), after.sent(), after.remote.evidence.requests[0]?.outcome], ["budget_exhausted", 0, "failed"]);
});

test("the ledger checks the time itself, and a clock that goes back is refused", (t) => {
  const ledger = opened(t, file(t));
  ledger.open(config(), "mock", yes);
  const reserve = (at: string) => ledger.reserve(keyOf(config()), 3, "workers.settings.get", at);
  for (const at of ["2025-12-31T23:59:59Z", "never"]) assert.throws(() => reserve(at), { reason: "remote_disabled" });
  assert.throws(() => ledger.reserve(keyOf(config()), Number.NaN, "workers.settings.get", "2026-01-01T00:10:00Z"), { reason: "dependency_failed" });
  assert.equal(reserve("2026-01-01T00:30:00Z"), 1);
  assert.throws(() => reserve("2026-01-01T00:10:00Z"), { reason: "dependency_failed" });
  assert.equal(reserve("2026-01-01T00:29:58Z"), 2, "two processes may differ by seconds");
  assert.throws(() => reserve("2026-01-01T01:00:00Z"), { reason: "remote_disabled" });
  assert.throws(() => reserve("2026-01-01T00:30:01Z"), { reason: "remote_disabled" });
});

test("a store that is full, damaged, changed or gone allows nothing", async (t) => {
  const key = keyOf(config(500));
  await t.test("full", () => {
    const path = file(t);
    const ledger = opened(t, path);
    ledger.open(config(500), "mock", yes);
    const full = opened(t, path);
    const real = DatabaseSync.prototype.prepare;
    const exec = mock.method(DatabaseSync.prototype, "prepare", function (this: DatabaseSync, sql: string) {
      if (sql.startsWith("INSERT INTO requests")) throw new Error(`database or disk is full: ${path}`);
      return real.call(this, sql);
    });
    try {
      assert.throws(() => full.reserve(key, 500, "workers.settings.get", "2026-01-01T00:00:01Z"), (error: Error) => (error as { reason?: string }).reason === "dependency_failed" && !error.message.includes(path));
    } finally {
      exec.mock.restore();
    }
    assert.equal(full.usage(key).requests.length, 0);
  });
  await t.test("damaged", () => {
    const path = file(t);
    writeFileSync(path, "not a database, but long enough to be read as one".repeat(50), { mode: 0o600 });
    assert.throws(() => new SqliteCanaryLedger(path), { reason: "dependency_failed" });
  });
  await t.test("a row is missing", () => {
    const path = file(t);
    const ledger = opened(t, path);
    ledger.open(config(500), "mock", yes);
    for (let i = 0; i < 3; i += 1) ledger.reserve(key, 500, "workers.settings.get", "2026-01-01T00:00:01Z");
    const raw = new DatabaseSync(path);
    assert.throws(() => raw.exec("DELETE FROM requests"), /kept/);
    assert.throws(() => raw.exec("UPDATE canaries SET request_limit = 900"), /fixed/);
    raw.exec("DROP TRIGGER requests_kept; DELETE FROM requests WHERE reservation = 2");
    raw.close();
    assert.throws(() => ledger.usage(key), { reason: "dependency_failed" });
  });
  await t.test("closed", async () => {
    const ledger = opened(t, file(t));
    ledger.open(config(), "mock", yes);
    const c = client(ledger);
    ledger.close();
    assert.deepEqual([await c.run(), c.sent(), c.credentials(), c.remote.evidence.stopped], ["dependency_failed", 0, 0, "dependency_failed"]);
  });
});

test("a client that cannot record an end sends nothing more", async (t) => {
  const ledger = opened(t, file(t));
  ledger.open(config(), "mock", yes);
  const settle = mock.method(ledger, "settle", () => { throw new Error("disk"); });
  const c = client(ledger);
  assert.equal(await c.run(), "audit_failed");
  assert.deepEqual([c.look().ready, c.look().operations.allowed, c.remote.evidence.stopped], [false, [], "audit_failed"]);
  settle.mock.restore();
  assert.deepEqual([await c.run(), c.sent(), c.remote.evidence.requests[0]?.outcome], ["audit_failed", 1, "unresolved"]);
});

test("only the owner can read the file", (t) => {
  const path = file(t);
  const before = process.umask(0);
  t.after(() => process.umask(before));
  opened(t, path).close();
  assert.equal(statSync(path).mode & 0o777, 0o600);
  symlinkSync(path, `${path}-link`);
  assert.throws(() => new SqliteCanaryLedger(`${path}-link`), { reason: "dependency_failed" });
  chmodSync(path, 0o644);
  assert.throws(() => new SqliteCanaryLedger(path), { reason: "dependency_failed" });
});

test("an end is recorded once", (t) => {
  const ledger = opened(t, file(t));
  ledger.open(config(), "mock", yes);
  const key = keyOf(config());
  const result = { outcome: "answered", status: 200, bytes: 1, duration_ms: 1, response_digest: null, rate_remaining: null } as const;
  const reservation = ledger.reserve(key, 3, "workers.settings.get", "2026-01-01T00:00:01Z");
  ledger.settle(key, reservation, result);
  assert.throws(() => ledger.settle(key, reservation, { ...result, status: 500 }), { reason: "dependency_failed" });
  assert.throws(() => ledger.settle(key, 2, result), { reason: "dependency_failed" });
  assert.equal(ledger.usage(key).requests[0]?.status, 200);
});

const WORKER = fileURLToPath(new URL("./canary-worker.ts", import.meta.url));
const start = (...given: string[]) => new Promise<{ sent: number; reason: string } | null>((resolve, reject) => {
  execFile(process.execPath, [WORKER, ...given], (error, out) => {
    // The crash drill alone expects SIGKILL. Do not print argv, paths or the ledger key.
    if (error) {
      if (given[4] === "crash" && error.signal === "SIGKILL" && !out) return resolve(null);
      return reject(new Error(`canary worker failed: ${error.signal ?? error.code ?? "unknown exit"}`));
    }
    if (!out.trim()) return reject(new Error("canary worker exited without a result"));
    try {
      const result = JSON.parse(out);
      if (!Number.isSafeInteger(result?.sent) || result.sent < 0 || typeof result.reason !== "string") {
        throw new Error();
      }
      resolve(result);
    } catch {
      reject(new Error("canary worker returned an invalid result"));
    }
  });
});

test("processes that run at the same time share 500 requests exactly", async (t) => {
  const path = file(t);
  const ledger = opened(t, path);
  ledger.open(config(500), "mock", yes);
  const key = JSON.stringify(keyOf(config(500)));
  const found = await Promise.all([start(path, key, "500", "400"), start(path, key, "500", "400")]);
  for (const result of found) assert.ok(result && ["", "budget_exhausted"].includes(result.reason), `worker stopped: ${result?.reason}`);
  assert.equal(found.reduce((sum, each) => sum + each!.sent, 0), 500);
  assert.ok(found.some((each) => each!.reason === "budget_exhausted"));
  const { requests } = ledger.usage(keyOf(config(500)));
  assert.deepEqual([requests.length, requests.every((each) => each.outcome === "answered")], [500, true]);
});

test("a ledger that another process holds for too long refuses and counts nothing", (t) => {
  const path = file(t);
  const ledger = opened(t, path);
  ledger.open(config(), "mock", yes);
  const other = new DatabaseSync(path);
  other.exec("BEGIN IMMEDIATE");
  assert.throws(() => ledger.reserve(keyOf(config()), 3, "workers.settings.get", "2026-01-01T00:00:01Z"), { reason: "dependency_failed" });
  other.exec("ROLLBACK");
  other.close();
  assert.equal(ledger.usage(keyOf(config())).requests.length, 0);
  assert.equal(ledger.reserve(keyOf(config()), 3, "workers.settings.get", "2026-01-01T00:00:01Z"), 1);
});

test("the worker retries opening after it encounters an exclusive SQLite lock", { timeout: 20_000 }, async (t) => {
  const path = file(t);
  const ledger = opened(t, path);
  const raw = config();
  ledger.open(raw, "mock", yes);
  const lock = new DatabaseSync(path);
  lock.exec("BEGIN EXCLUSIVE");
  t.after(() => lock.close());
  const child = fork(WORKER, [path, JSON.stringify(keyOf(raw)), "3", "1", ""], { silent: true });
  t.after(() => { if (child.exitCode === null) child.kill(); });
  let retries = 0;
  let stdout = "";
  child.stdout!.setEncoding("utf8").on("data", (text: string) => { stdout += text; });
  child.on("message", (value: unknown) => {
    if (value !== "open_retried") return;
    if (retries++ === 0) lock.exec("ROLLBACK");
  });
  await new Promise<void>((resolve, reject) => {
    child.once("error", reject);
    child.once("close", (code, signal) => code === 0 ? resolve() : reject(new Error(`canary worker failed: ${signal ?? code}`)));
  });
  assert.ok(retries >= 1);
  assert.deepEqual(JSON.parse(stdout), { sent: 1, reason: "" });
  assert.deepEqual(ledger.usage(keyOf(raw)).requests.map((each) => each.outcome), ["answered"]);
});

test("the last request of a process that was killed counts, and its record reads the same each time", async (t) => {
  const path = file(t);
  opened(t, path).open(config(1), "mock", yes);
  assert.equal(await start(path, JSON.stringify(keyOf(config(1))), "1", "1", "crash"), null);
  const replay = () => client(opened(t, path), config(1));
  const c = replay();
  assert.deepEqual([await c.run(), c.sent()], ["budget_exhausted", 0]);
  assert.equal(c.remote.evidence.requests[0]?.outcome, "unresolved");
  assert.equal(JSON.stringify(replay().remote.evidence), JSON.stringify(replay().remote.evidence));
  assert.ok(!JSON.stringify([c.remote.evidence, c.look()]).includes(ACCOUNT_ID));
});

test("preflight and reservation after restart agree on a settled refusal and the shared cap", (t) => {
  const path = file(t);
  const raw = config(2);
  const key = keyOf(raw);
  const first = opened(t, path);
  const operation = "workers.settings.get";
  const other = "accounts.tokens.verify";
  const at = "2026-01-01T00:00:01Z";
  first.open(raw, "mock", yes);
  const reservation = first.reserve(key, 2, operation, at);
  first.settle(key, reservation, {
    outcome: "answered", status: 403, bytes: 0, duration_ms: 0, response_digest: null, rate_remaining: null,
  });
  first.close();
  const second = opened(t, path);
  assert.equal(second.refusal(key, 2, operation), "provider_forbidden");
  assert.throws(() => second.reserve(key, 2, operation, at), { reason: "provider_forbidden" });
  assert.equal(second.refusal(key, 2, other), null);
  assert.equal(second.reserve(key, 2, other, at), 2);
  assert.equal(second.refusal(key, 2, other), "budget_exhausted");
  assert.throws(() => second.reserve(key, 2, other, at), { reason: "budget_exhausted" });
  assert.deepEqual(second.usage(key).requests.map(({ reservation, status }) => [reservation, status]), [[1, 403], [2, null]]);
});
