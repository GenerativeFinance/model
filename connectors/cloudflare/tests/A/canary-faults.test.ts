/** The ledger of a canary under damage and under processes that are killed at any moment. No test sends anything. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { digest } from "../../contracts/v1/canonical.ts";
import type { Json } from "../../contracts/v1/canonical.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import { OPERATIONS, REGISTRY_DIGEST } from "../../registry/registry.ts";
import { ManualClock, respond } from "../../testing.ts";
import type { CanaryKey } from "../../transport/canary.ts";
import type { NetworkPort } from "../../transport/remote.ts";
import { CanaryConfig, RemoteReads } from "../../transport/remote.ts";
import { SqliteCanaryLedger } from "../../transport/canary-store.ts";

const OPERATION = "workers.settings.get";
const AT = "2026-01-01T00:00:01Z";
const DONE = { outcome: "answered", status: 200, bytes: 1, duration_ms: 1, response_digest: "a".repeat(64), rate_remaining: null } as const;
const request = {
  operationId: OPERATION, audience: "rest" as const, method: "GET" as const, body: null,
  headers: { authorization: "Bearer synthetic-token" },
  url: `https://api.cloudflare.com/client/v4/accounts/${"0".repeat(32)}/workers/scripts/a/settings`,
};
const config = (requests: number, ref = "approval-1") => ({
  contract: "gefi.cloudflare.canary.v1", enabled: true, environment: "dev",
  authorization: { ref, approved_by: "owner", starts_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T12:00:00Z" },
  account_id: "0".repeat(32), zone_ids: [], operations: [OPERATION],
  limits: { requests, retries_per_call: 0, timeout_ms: 1000, response_bytes: 4096 },
});
const keyOf = (raw: ReturnType<typeof config>): CanaryKey => ({ ref: raw.authorization.ref, config: digest(raw as unknown as Json), registry: REGISTRY_DIGEST, integration: "mock" });
function place(t: TestContext): string {
  const folder = mkdtempSync(join(tmpdir(), "canary-faults-"));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  return join(folder, "ledger.db");
}
function open<T>(path: string, use: (ledger: SqliteCanaryLedger) => T): T {
  const ledger = new SqliteCanaryLedger(path);
  try {
    return use(ledger);
  } finally {
    ledger.close();
  }
}
/** Small, repeatable and good enough to choose places. */
function dice(seed: number): (sides: number) => number {
  let state = seed;
  return (sides) => {
    state = (state * 1_103_515_245 + 12_345) % 2_147_483_648;
    return Math.floor((state / 2_147_483_648) * sides);
  };
}

test("no damage to the file gives a request back", (t) => {
  const path = place(t);
  const [raw, used, limit] = [config(40), 36, 40];
  const key = keyOf(raw);
  open(path, (ledger) => {
    ledger.open(raw, "mock", () => true);
    ledger.open(config(40, "approval-2"), "mock", () => true);
    for (let i = 0; i < used; i += 1) ledger.settle(key, ledger.reserve(key, limit, OPERATION, AT), DONE);
  });
  const good = readFileSync(path);
  const pick = dice(7);
  const seen = { refused: 0, exact: 0 };
  for (let round = 0; round < 600; round += 1) {
    let bad = Buffer.from(good);
    if (round % 3 === 0) bad = bad.subarray(0, pick(bad.length));
    else if (round % 3 === 1) bad.fill(0, 4096 * pick(good.length / 4096), 4096 * pick(good.length / 4096 + 1));
    else {
      const at = pick(bad.length);
      bad[at] = bad[at]! ^ (1 << pick(8));
    }
    writeFileSync(path, bad);
    rmSync(`${path}-journal`, { force: true });
    let more = 0;
    try {
      open(path, (ledger) => {
        assert.equal(ledger.usage(key).requests.length, used, `round ${round}: a shorter count was believed`);
        for (; more <= limit; more += 1) ledger.reserve(key, limit, OPERATION, AT);
      });
    } catch (error) {
      if (!(error instanceof ConnectorError)) throw error;
    }
    assert.ok(more <= limit - used, `round ${round}: ${more} requests instead of ${limit - used}`);
    seen[more === limit - used ? "exact" : "refused"] += 1;
  }
  assert.ok(seen.refused > 200 && seen.exact > 50, JSON.stringify(seen));
});

/** Resolves when the ledger holds more requests than before. */
async function wrote(path: string, key: CanaryKey, before: number): Promise<void> {
  for (const end = Date.now() + 60_000; Date.now() < end; await sleep(10)) {
    try {
      if (open(path, (ledger) => ledger.usage(key)).requests.length > before) return;
    } catch (error) {
      if (!(error instanceof ConnectorError)) throw error; // held by a process at this moment
    }
  }
  throw new Error("no process wrote a request within a minute");
}

test("processes that are killed at any moment lose no request and leave a readable ledger", async (t) => {
  const path = place(t);
  const raw = config(500);
  const key = keyOf(raw);
  open(path, (ledger) => ledger.open(raw, "mock", () => true));
  const worker = fileURLToPath(new URL("./canary-worker.ts", import.meta.url));
  const pick = dice(11);
  let before = 0;
  // At most 30 requests for each process and round, so that some of the 500 are left for the end.
  for (let round = 0; round < 5; round += 1) {
    const children = [0, 1, 2].map(() => spawn(process.execPath, [worker, path, JSON.stringify(key), "500", "30", ""], { stdio: "ignore" }));
    const ended = Promise.all(children.map((child) => new Promise<void>((resolve) => child.on("exit", () => resolve()))));
    // Not after a fixed time: on a busy machine the processes would not even have started.
    await wrote(path, key, before);
    await sleep(pick(60));
    children.forEach((child) => child.kill("SIGKILL"));
    await ended;
    const { requests, stopped } = open(path, (ledger) => ledger.usage(key));
    assert.equal(stopped, null);
    assert.ok(requests.length > before, "a restart goes on from the same count");
    assert.deepEqual(requests.map((each) => each.reservation), requests.map((_, index) => index + 1));
    assert.ok(requests.filter((each) => each.outcome === "unresolved").length <= 3 * (round + 1), "at most one open request for each process");
    before = requests.length;
  }
  assert.ok(before > 0, "the processes did something before they were killed");
  // Whatever is left can be used, and then it ends.
  const rest = open(path, (ledger) => {
    let count = 0;
    try {
      for (; count <= 500; count += 1) ledger.reserve(key, 500, OPERATION, AT);
    } catch (error) {
      assert.equal((error as ConnectorError).reason, "budget_exhausted");
    }
    return count;
  });
  assert.equal(rest, 500 - before);
});

test("a ledger of an earlier format is refused and not read as empty", (t) => {
  const path = place(t);
  open(path, (ledger) => ledger.open(config(3), "mock", () => true));
  const text = readFileSync(path).toString("latin1").replaceAll("checksum TEXT", "chequeno TEXT");
  writeFileSync(path, Buffer.from(text, "latin1"));
  assert.throws(() => open(path, (ledger) => ledger.reserve(keyOf(config(3)), 3, OPERATION, AT)), { reason: "dependency_failed" });
});

test("an authorization that ends while clients work stops all of them, also in the middle of an answer", async (t) => {
  const path = place(t);
  const raw = config(500);
  open(path, (ledger) => ledger.open(raw, "mock", () => true));
  const clock = new ManualClock();
  clock.advance(12 * 3_600_000 - 5);
  let sent = 0;
  // Every request takes a millisecond, so the authorization ends after five of them.
  const network: NetworkPort = {
    integration: "mock",
    fetch: async () => {
      sent += 1;
      clock.advance(1);
      return respond(200, "{}");
    },
  };
  const clients = [0, 1, 2].map(() => new SqliteCanaryLedger(path));
  t.after(() => clients.forEach((ledger) => ledger.close()));
  const seen: string[] = [];
  for (let round = 0; round < 4; round += 1) {
    await Promise.all(clients.map(async (ledger) => {
      try {
        const answer = await new RemoteReads(raw, network, clock, ledger).send(request, new AbortController().signal);
        for await (const _ of answer.body);
        seen.push("answered");
      } catch (error) {
        seen.push((error as ConnectorError).reason);
      }
    }));
  }
  assert.equal(sent, 5);
  assert.deepEqual([seen.filter((each) => each === "answered").length, seen.filter((each) => each === "remote_disabled").length], [5, 7]);
  // The ledger knows the end by itself, whatever the clock of a client says.
  assert.throws(() => clients[0]!.reserve(keyOf(raw), 500, OPERATION, "2026-01-01T12:00:00Z"), ConnectorError);
  assert.equal(clients[1]!.usage(keyOf(raw)).requests.length, 5);
});

test("an observed expiry survives a restart and an earlier clock", async (t) => {
  const path = place(t);
  const raw = config(3);
  open(path, (ledger) => ledger.open(raw, "mock", () => true));
  const later = new ManualClock();
  later.advance(12 * 3_600_000);
  let sent = 0;
  const network: NetworkPort = { integration: "mock", fetch: async () => { sent += 1; return respond(200, "{}"); } };
  const first = new SqliteCanaryLedger(path);
  try {
    await assert.rejects(new RemoteReads(raw, network, later, first).send(request, new AbortController().signal), { reason: "remote_disabled" });
  } finally {
    first.close();
  }
  const restarted = new SqliteCanaryLedger(path);
  t.after(() => restarted.close());
  await assert.rejects(new RemoteReads(raw, network, new ManualClock(), restarted).send(request, new AbortController().signal), { reason: "remote_disabled" });
  assert.deepEqual([sent, restarted.usage(keyOf(raw))], [0, { stopped: "remote_disabled", requests: [] }]);
});

test("cancellation before reservation spends nothing; expiry during reservation counts without a send", async (t) => {
  const path = place(t);
  const raw = config(3);
  const clock = new ManualClock();
  clock.advance(12 * 3_600_000 - 100);
  class DelayedLedger extends SqliteCanaryLedger {
    override reserve(...args: Parameters<SqliteCanaryLedger["reserve"]>): number {
      const reserved = super.reserve(...args);
      clock.advance(100);
      return reserved;
    }
  }
  const ledger = new DelayedLedger(path);
  t.after(() => ledger.close());
  ledger.open(raw, "mock", () => true);
  let sent = 0;
  const network: NetworkPort = { integration: "mock", fetch: async () => { sent += 1; return respond(200, "{}"); } };
  const remote = new RemoteReads(raw, network, clock, ledger);
  await assert.rejects(remote.send(request, AbortSignal.abort()), { reason: "cancelled" });
  assert.equal(ledger.usage(keyOf(raw)).requests.length, 0);
  await assert.rejects(remote.send(request, new AbortController().signal), { reason: "remote_disabled" });
  assert.deepEqual([sent, remote.evidence.stopped, remote.evidence.requests.map((each) => each.outcome)], [0, "remote_disabled", ["failed"]]);
});

test("dispatch consumes only the atomic reservation and keeps the preflight read independent", async (t) => {
  const raw = config(1);
  let inspections = 0;
  let histories = 0;
  let reservations = 0;
  let sent = 0;
  class MeasuredLedger extends SqliteCanaryLedger {
    override refusal(key: CanaryKey, limit: number, operation: string) {
      inspections += 1;
      return super.refusal(key, limit, operation);
    }
    override usage(key: CanaryKey) {
      histories += 1;
      return super.usage(key);
    }
    override reserve(key: CanaryKey, limit: number, operation: string, at: string) {
      reservations += 1;
      return super.reserve(key, limit, operation, at);
    }
  }
  const ledger = new MeasuredLedger(place(t));
  t.after(() => ledger.close());
  ledger.open(raw, "mock", () => true);
  const remote = new RemoteReads(raw, {
    integration: "mock", fetch: async () => { sent += 1; return respond(200, "{}"); },
  }, new ManualClock(), ledger);
  assert.equal(remote.refusal(OPERATION), null);
  const answer = await remote.send(request, new AbortController().signal);
  for await (const _ of answer.body) { /* settle */ }
  await assert.rejects(remote.send(request, new AbortController().signal), { reason: "budget_exhausted" });
  assert.deepEqual([inspections, histories, reservations, sent], [1, 0, 2, 1]);
  assert.equal(remote.evidence.requests.length, 1);
  assert.equal(histories, 1);
});

test("the checklist for the owner names exactly what the template asks for", () => {
  const read = (name: string) => readFileSync(new URL(`../../architecture/${name}`, import.meta.url), "utf8");
  const template = CanaryConfig.parse(JSON.parse(read("canary.template.json")));
  assert.deepEqual([template.enabled, template.authorization, template.account_id], [false, null, null]);
  const text = read("canary-checklist.md");
  const rows = [...text.matchAll(/^\| `([a-z0-9_.]+)` \| `(\w+) ([^`]+)` \| ([^|]+) \|/gm)].map(([, id, method, path, permission]) => [id, method, path, permission]);
  assert.deepEqual(rows, template.operations.map((id) => {
    const { method, path, permission } = OPERATIONS.get(id)!;
    return [id, method, path, permission];
  }));
  const { requests, retries_per_call, timeout_ms, response_bytes } = template.limits;
  assert.deepEqual([requests, retries_per_call, timeout_ms, response_bytes], [20, 1, 5000, 1_048_576]);
  assert.match(text, /20 requests in total .* one retry for each call, 5 seconds and 1 MiB/s);
});
