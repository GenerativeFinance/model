/** Credentials on local test storage: rotation, permission discovery, withdrawal and leaks. integration: mock */
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { copyFileSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { inspect } from "node:util";
import { OperatorActions, Register } from "../../audit/register.ts";
import { Credentials, GRANT_CHECK_SECONDS, type TokenStatus } from "../../identity/credentials.ts";
import { compareGrant, type Discovery, Lifecycle, ROTATION_OVERLAP_SECONDS } from "../../identity/rotation.ts";
import { LocalVault, MAX_OVERLAP_SECONDS } from "../../identity/store.ts";
import { SyntheticVault, type CredentialRecord, type Secret } from "../../identity/vault.ts";
import { ceiling, RULES } from "../../policy/operations.ts";
import { codeOf } from "../../policy/reasons.ts";
import { NOW, sign, World } from "./world.ts";

const secret = (): string => `synthetic-${randomBytes(24).toString("hex")}`;
const DAY = 86_400;

function start(t: TestContext) {
  const w = new World();
  t.after(() => w.close());
  const key = randomBytes(32);
  const path = join(w.dir, "vault.sqlite");
  const vault = new LocalVault(path, key, w.clock);
  t.after(() => { try { vault.close(); } catch { /* closed by the test */ } });
  const profile = w.profile();
  const handle = profile.vault.find((v) => v.role === "reader")!.handle;
  const record: Omit<CredentialRecord, "generation"> = {
    handle, type: "account_token", project: profile.project, environment: "dev", role: "reader", account: profile.account.id, zones: profile.zones.map((z) => z.id),
    permissions: [...ceiling("reader", "dev")], not_before: NOW - 60, expires_at: NOW + 90 * DAY,
  }; // prettier-ignore
  const found = (r: CredentialRecord): Discovery => ({ complete: true, account: r.account, zones: r.zones, permissions: r.permissions, expires_at: r.expires_at });
  const world = { status: { status: "active", expires_at: null } as TokenStatus, discover: found as (r: CredentialRecord) => Discovery | null, revoke: true as boolean | "down", revoked: [] as string[] };
  const verifier = { verify: () => Promise.resolve(world.status) };
  const admin = {
    discover: async (r: CredentialRecord) => world.discover(r),
    revoke: async (r: CredentialRecord) => { if (world.revoke === "down") throw new Error("down"); if (world.revoke) world.revoked.push(`${r.handle}#${r.generation}`); return world.revoke; },
  };
  const credentials = new Credentials(vault, verifier, w.ledger, w.clock, vault);
  const operator = new OperatorActions(w.ledger, new Register(join(w.dir, "register.jsonl"), null, w.clock));
  const life = new Lifecycle({ vault, verifier, admin, operator, credentials, clock: w.clock });
  const rule = RULES.get("inspect:worker")!;
  const lease = async () => { const l = await credentials.lease(profile, rule, null); const raw = l.secret.use((x) => x); l.secret.destroy(); return { generation: l.generation, raw }; };
  const withdrawal = (generation: number) => sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "credential", identity: `${handle}#${generation}` });
  return { w, vault, path, key, profile, handle, record, world, found, credentials, life, lease, withdrawal };
}

test("verification accounts for elapsed time before returning a lease", async (t) => {
  const x = start(t);
  const rule = RULES.get("inspect:worker")!;
  await x.life.admit(x.record, secret());
  const check = (expires_at: number, elapsed: number, checked = x.w.now) => new Credentials(x.vault, {
    verify: async () => { x.w.now += elapsed; return { status: "active", expires_at }; },
  }, x.w.ledger, x.w.clock, { checkedAt: async () => checked }).lease(x.profile, rule, null);
  await assert.rejects(check(x.w.now + 1, 1), { code: "credential_inactive" });
  await assert.rejects(check(Number.NaN, 0), { code: "credential_inactive" });
  await assert.rejects(check(x.w.now + 60, 2, x.w.now - 86_399), { code: "permission_missing" });
});

test("parallel leases share a provider verification and keep separate secrets", async (t) => {
  const x = start(t);
  const rule = RULES.get("inspect:worker")!;
  await x.life.admit(x.record, secret());
  const release = Promise.withResolvers<TokenStatus>();
  const allOpened = Promise.withResolvers<void>();
  let opened = 0;
  let verified = 0;
  const count = 24;
  const credentials = new Credentials({
    describe: (handle) => x.vault.describe(handle),
    open: async (handle, generation) => {
      const value = await x.vault.open(handle, generation);
      if (++opened === count) allOpened.resolve();
      return value;
    },
  }, { verify: () => { verified++; return release.promise; } }, x.w.ledger, x.w.clock, x.vault);
  const waiting = Array.from({ length: count }, () => credentials.lease(x.profile, rule, null));
  await allOpened.promise;
  release.resolve({ status: "active", expires_at: x.w.now + 10 });
  const leases = await Promise.all(waiting);
  assert.equal(verified, 1);
  assert.equal(new Set(leases.map((lease) => lease.secret)).size, count);
  leases.forEach((lease) => lease.secret.destroy());
  x.w.now += 10;
  await assert.rejects(credentials.lease(x.profile, rule, null), { code: "credential_inactive" });
  assert.equal(verified, 2, "expiry still invalidates the shared result");
});

test("clearing a generation's verification prevents a delayed answer from issuing a lease", async (t) => {
  const x = start(t);
  const rule = RULES.get("inspect:worker")!;
  await x.life.admit(x.record, secret());
  const started = Promise.withResolvers<Secret>();
  const release = Promise.withResolvers<TokenStatus>();
  let verified = 0;
  const credentials = new Credentials(x.vault, {
    verify: async (_, value) => {
      if (++verified !== 1) return { status: "disabled", expires_at: null };
      started.resolve(value);
      return release.promise;
    },
  }, x.w.ledger, x.w.clock, x.vault);
  const pending = credentials.lease(x.profile, rule, null);
  const held = await started.promise;
  credentials.forget();
  const rejected = assert.rejects(pending, { code: "credential_changed" });
  release.resolve({ status: "active", expires_at: null });
  await rejected;
  assert.throws(() => held.use(() => true), { code: "credential_unavailable" });
  await assert.rejects(credentials.lease(x.profile, rule, null), { code: "credential_inactive" });
  assert.equal(verified, 2);
});

test("an overdue verifier cannot keep a later lease waiting or refresh its answer", async (t) => {
  const x = start(t);
  await x.life.admit(x.record, secret());
  const asked = Promise.withResolvers<void>();
  const delayed = Promise.withResolvers<TokenStatus>();
  let checks = 0;
  const credentials = new Credentials(x.vault, {
    verify: async () => {
      if (++checks !== 1) return { status: "disabled", expires_at: null };
      asked.resolve();
      return delayed.promise;
    },
  }, x.w.ledger, x.w.clock, x.vault);
  const lease = () => credentials.lease(x.profile, RULES.get("inspect:worker")!, null);
  const old = lease();
  await asked.promise;
  x.w.now += 60;
  await assert.rejects(lease(), { code: "credential_inactive" });
  const denied = assert.rejects(old, { code: "credential_unavailable" });
  delayed.resolve({ status: "active", expires_at: null });
  await denied;
  assert.equal(checks, 2);
});

test("a replacement after withdrawal gets a new identity and no cached verdict", async (t) => {
  const x = start(t);
  const vault = new SyntheticVault();
  const first = vault.put(x.record);
  let checks = 0;
  const credentials = new Credentials(vault, {
    verify: async () => ({ status: ++checks === 1 ? "active" : "disabled", expires_at: null }),
  }, x.w.ledger, x.w.clock);
  const lease = () => credentials.lease(x.profile, RULES.get("inspect:worker")!, null);
  (await lease()).secret.destroy();
  vault.withdraw(first.handle);
  assert.equal(vault.put(x.record).generation, first.generation + 1);
  assert.equal(await vault.open(first.handle, first.generation), null);
  await assert.rejects(lease(), { code: "credential_inactive" });
  assert.equal(checks, 2);
});

test("a token that expires during discovery never becomes current", async (t) => {
  const x = start(t);
  x.world.discover = (record) => ({ ...x.found(record), expires_at: x.w.now });
  await assert.rejects(x.life.admit(x.record, secret()), { code: "credential_inactive" });
  assert.equal(await x.vault.describe(x.handle), null);
});

test("a rotation gives new work the new token, and lets a request that is under way finish with the old one", async (t) => {
  const x = start(t);
  const [one, two] = [secret(), secret()];
  await x.life.admit(x.record, one);
  assert.deepEqual(await x.lease(), { generation: 1, raw: one });
  await x.life.admit(x.record, two, 600);
  assert.deepEqual(await x.lease(), { generation: 2, raw: two });
  // What began with the first one keeps it, for as long as it may finish, and what begins now never gets it.
  const began = (generation: number) => x.credentials.lease(x.profile, RULES.get("inspect:worker")!, null, generation);
  const kept = await began(1);
  assert.deepEqual([kept.generation, kept.secret.use((raw) => raw)], [1, one]);
  kept.secret.destroy();
  await assert.rejects(began(3), { code: "credential_changed" }, "a generation that never was");
  x.w.now += 599;
  (await began(1)).secret.destroy();
  x.w.now += 1;
  await assert.rejects(began(1), { code: "credential_changed" }, "its time is over");
  assert.equal(await x.vault.open(x.handle, 1), null, "the overlap ends by itself");
  assert.equal(x.vault.sweep(), 1);
  assert.deepEqual(x.vault.list(x.handle).map((i) => i.state), ["withdrawn", "current"]);
  assert.deepEqual(await x.life.confirm(), []);
  assert.deepEqual(x.world.revoked, [`${x.handle}#1`], "and the provider was told");
  assert.throws(() => x.vault.activate(x.handle, 2, MAX_OVERLAP_SECONDS + 1), { code: "credential_mismatch" });
  await assert.rejects(x.life.admit(x.record, two), { code: "credential_changed" }, "the same secret is no rotation");
  await assert.rejects(x.life.admit({ ...x.record, role: "destructive" }, secret()), { code: "credential_mismatch" }, "a handle keeps its role");
});

test("what the provider grants has to be what was recorded, no more and no less", async (t) => {
  const x = start(t);
  await x.life.admit(x.record, secret());
  const other = x.w.profile("demo-seven");
  const cases: [string, string, (d: Discovery) => Discovery | null][] = [
    ["no answer", "credential_unavailable", () => null],
    ["a part of it", "credential_unavailable", (d) => ({ ...d, complete: false })],
    ["one permission more", "permission_excessive", (d) => ({ ...d, permissions: [...d.permissions, "Workers Scripts Write"] })],
    ["one permission less", "permission_missing", (d) => ({ ...d, permissions: d.permissions.slice(1) })],
    ["another account", "credential_mismatch", (d) => ({ ...d, account: other.account.id })],
    ["another zone as well", "credential_mismatch", (d) => ({ ...d, zones: [...d.zones!, other.zones[0]!.id] })],
    ["every zone", "credential_mismatch", (d) => ({ ...d, zones: null })],
    ["a zone less", "permission_missing", (d) => ({ ...d, zones: [] })],
    ["no end", "credential_mismatch", (d) => ({ ...d, expires_at: null })],
    ["a later end", "credential_mismatch", (d) => ({ ...d, expires_at: d.expires_at! + 1 })],
  ];
  for (const [name, code, edit] of cases) {
    x.world.discover = (r) => edit(x.found(r));
    await assert.rejects(x.life.admit(x.record, secret()), { code }, name);
    assert.equal((await x.lease()).generation, 1, `${name}: the one before keeps working`);
  }
  // A record that itself claims too much is refused, although the provider agrees with it.
  const greedy = { ...x.record, permissions: [...x.record.permissions, "Workers Scripts Write"], generation: 1 };
  assert.throws(() => compareGrant(greedy, x.found(greedy)), { code: "permission_excessive" });
  assert.deepEqual(x.vault.list(x.handle).slice(1).map((i) => i.state), cases.map(() => "withdrawn"));
  assert.equal(x.vault.unconfirmed().length, cases.length, "each refused token still has to be ended at the provider");
});

test("a token that is not active, not yet valid or already over is not taken in", async (t) => {
  const x = start(t);
  for (const status of [{ status: "disabled", expires_at: null }, { status: "unknown", expires_at: null }, { status: "active", expires_at: NOW }] as TokenStatus[]) {
    x.world.status = status;
    await assert.rejects(x.life.admit(x.record, secret()), { code: "credential_inactive" });
  }
  x.world.status = { status: "active", expires_at: null };
  await assert.rejects(x.life.admit({ ...x.record, not_before: NOW + 1 }, secret()), { code: "credential_inactive" });
  await assert.rejects(x.life.admit({ ...x.record, expires_at: NOW }, secret()), { code: "credential_inactive" });
  await assert.rejects(x.lease(), { code: "credential_unavailable" });
  // In its first second it is taken in, and a request may use it.
  await x.life.admit({ ...x.record, not_before: NOW }, secret());
  assert.ok((await x.lease()).generation > 0);
});

test("the credential before may finish for the longest overlap, and not a second more", async (t) => {
  const x = start(t);
  await x.life.admit(x.record, secret());
  await x.life.admit(x.record, secret(), MAX_OVERLAP_SECONDS);
  x.w.now += MAX_OVERLAP_SECONDS - 1;
  assert.ok(await x.vault.open(x.handle, 1));
  x.w.now += 1;
  assert.equal(await x.vault.open(x.handle, 1), null);
});

test("permissions that change later end the credential, and an old check no longer counts", async (t) => {
  const x = start(t);
  await x.life.admit(x.record, secret());
  x.w.now += GRANT_CHECK_SECONDS;
  await assert.rejects(x.lease(), { code: "permission_missing" }, "nobody looked for a day");
  assert.deepEqual(await x.life.recheck(), []);
  assert.equal((await x.lease()).generation, 1);
  // The provider is down: nothing is proven, and nothing is erased.
  x.world.discover = () => { throw new Error("down"); };
  assert.deepEqual(await x.life.recheck(), [{ handle: x.handle, generation: 1, reason: "credential_unavailable" }]);
  assert.equal((await x.lease()).generation, 1);
  // The same for a part of an answer, whatever is missing from it.
  for (const part of [{}, { permissions: [] }, { zones: null }, { zones: [] }, { expires_at: null }]) {
    x.world.discover = (r) => ({ ...x.found(r), complete: false, ...part });
    assert.deepEqual(await x.life.recheck(), [{ handle: x.handle, generation: 1, reason: "credential_unavailable" }], JSON.stringify(part));
    assert.equal((await x.lease()).generation, 1);
  }
  // But what a part of an answer does show counts.
  x.world.discover = (r) => ({ ...x.found(r), complete: false, permissions: [...r.permissions, "Workers Scripts Write"] });
  assert.deepEqual(await x.life.recheck(), [{ handle: x.handle, generation: 1, reason: "permission_excessive" }]);
  await assert.rejects(x.lease(), { code: "credential_unavailable" });
});

test("expiry stops the credential, and is announced before", async (t) => {
  const x = start(t);
  await x.life.admit({ ...x.record, expires_at: NOW + 10 * DAY }, secret());
  assert.deepEqual([x.life.due(9 * DAY), x.life.due(10 * DAY)], [[], [x.handle]]);
  x.w.now += 10 * DAY;
  await assert.rejects(x.lease(), { code: "credential_inactive" });
  assert.equal(x.vault.sweep(), 1);
  assert.deepEqual(x.life.due(0), [x.handle]);
});

test("a withdrawal holds at once, also when the provider is down and after a restart with an older vault file", async (t) => {
  const x = start(t);
  await x.life.admit(x.record, secret());
  const old = join(x.w.dir, "older.sqlite");
  copyFileSync(x.path, old);
  x.world.revoke = "down";
  const { unconfirmed } = await x.life.revoke(x.withdrawal(1));
  assert.deepEqual(unconfirmed, [{ handle: x.handle, generation: 1 }]);
  await assert.rejects(x.lease(), { code: "credential_unavailable" });
  // Somebody puts the older vault file back. The ledger remembers.
  const older = new LocalVault(old, x.key, x.w.clock);
  t.after(() => older.close());
  const again = new Credentials(older, { verify: () => Promise.resolve(x.world.status) }, x.w.ledger, x.w.clock, older);
  await assert.rejects(again.lease(x.profile, RULES.get("inspect:worker")!, null), { code: "credential_revoked" });
  x.world.revoke = false;
  assert.equal((await x.life.confirm()).length, 1, "an answer that is no yes counts as none");
  x.world.revoke = true;
  assert.deepEqual(await x.life.confirm(), []);
  // The number is not used again.
  assert.equal((await x.life.admit(x.record, secret())).generation, 2);
  assert.equal((await x.lease()).generation, 2);
  for (const bad of [sign("reviewer", x.withdrawal(2).body), { ...x.withdrawal(2), mac: "0".repeat(64) }]) await assert.rejects(x.life.revoke(bad));
  await assert.rejects(x.life.revoke(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "principal", identity: "demo-gefi-agent" })), { code: "document_malformed" });
  assert.equal((await x.lease()).generation, 2);
});

test("a process that dies in a rotation leaves the old credential in use, and the rest is cleared up", async (t) => {
  const x = start(t);
  await x.life.admit(x.record, secret());
  const half = x.vault.stage(x.record, secret());
  assert.throws(() => x.vault.stage(x.record, secret()), { code: "resource_busy" });
  assert.throws(() => x.vault.activate(x.handle, half.generation), { code: "permission_missing" }, "never without a check");
  assert.equal(await x.vault.open(x.handle, half.generation), null);
  x.vault.close();
  const vault = new LocalVault(x.path, x.key, x.w.clock);
  t.after(() => vault.close());
  assert.equal((await vault.describe(x.handle))!.generation, 1);
  const life = new Lifecycle({ vault, verifier: null!, admin: null!, operator: null!, credentials: null!, clock: x.w.clock });
  assert.equal(life.recover(), 1);
  assert.deepEqual(vault.list(x.handle).map((i) => i.state), ["current", "withdrawn"]);
});

test("a row that was edited, moved or sealed with another key is not used", async (t) => {
  const x = start(t);
  await x.life.admit(x.record, secret());
  await x.life.admit(x.record, secret(), 60);
  const attack = async (name: string, sql: string, key = x.key): Promise<void> => {
    const path = join(x.w.dir, `${name}.sqlite`);
    copyFileSync(x.path, path);
    const db = new DatabaseSync(path);
    db.exec(sql);
    db.close();
    const vault = new LocalVault(path, key, x.w.clock);
    await assert.rejects(vault.describe(x.handle), { code: "integrity_failed" }, name);
    vault.close();
  };
  await attack("edited", "UPDATE credentials SET sealed = zeroblob(length(sealed)) WHERE generation = 2");
  await attack("cut", "UPDATE credentials SET sealed = substr(sealed, 1, 12)");
  await attack("swapped", "UPDATE credentials SET generation = 3 - generation + 10; UPDATE credentials SET generation = generation - 10");
  await attack("older-row", "UPDATE credentials SET sealed = (SELECT sealed FROM credentials WHERE generation = 1)");
  await attack("other-key", "SELECT 1", randomBytes(32));
});

test("only synthetic secrets are taken, and no error, file, log or printout shows one", async (t) => {
  const x = start(t);
  const raw = secret();
  await x.life.admit(x.record, raw);
  const real = "cfat_" + "Q".repeat(40); // Has the form of a real token, and is none.
  const errors: unknown[] = [];
  await x.life.admit(x.record, real).catch((e: unknown) => errors.push(e));
  x.world.discover = () => { throw new Error(`bad token ${raw}`); };
  await x.life.admit(x.record, secret()).catch((e: unknown) => errors.push(e));
  assert.deepEqual(errors.map(codeOf), ["credential_mismatch", "credential_unavailable"]);
  const files = readdirSync(x.w.dir).map((f) => readFileSync(join(x.w.dir, f)).toString("latin1"));
  const shown = [...files, inspect(errors, { depth: 9 }), inspect(x.vault, { depth: 9 }), inspect(x.life, { depth: 9 }), JSON.stringify(x.vault.list(x.handle)), JSON.stringify(await x.life.recheck()), JSON.stringify(x.w.events())].join("\n");
  for (const s of [raw, real, Buffer.from(raw).toString("base64").slice(0, 40)]) assert.ok(!shown.includes(s));
  await x.life.revoke(x.withdrawal(1));
  assert.equal(x.vault.list(x.handle)[0]!.state, "withdrawn");
});

test("a record that a store hands out is compared field by field, and with the zone that is asked for", async (t) => {
  const x = start(t);
  const zone = x.profile.zones[0]!.id;
  const good: CredentialRecord = { ...x.record, generation: 1 };
  const select = (edit: Partial<CredentialRecord> | null, rule = "inspect:worker", asked: string | null = null, checked: number | null = NOW) =>
    new Credentials({ describe: async () => (edit && { ...good, ...edit }), open: async () => null }, { verify: async () => ({ status: "active", expires_at: null }) }, x.w.ledger, x.w.clock, { checkedAt: async () => checked }).select(x.profile, RULES.get(rule)!, asked);
  await select({});
  await select({}, "inspect:dns_record", zone);
  const wrong: [string, Partial<CredentialRecord>][] = [
    ["another handle", { handle: x.profile.vault[1]!.handle }], ["another project", { project: "demo-two" }], ["another environment", { environment: "prod" }], ["another role", { role: "dev_writer" }],
    ["another account", { account: "b".repeat(32) }], ["a foreign zone", { zones: [zone, "c".repeat(32)] }], ["a global key", { type: "global_key" as never }],
  ];
  for (const [name, edit] of wrong) await assert.rejects(select(edit), { code: "credential_mismatch" }, name);
  await assert.rejects(select({ zones: [] }, "inspect:dns_record", zone), { code: "credential_mismatch" }, "it does not cover the zone");
  await assert.rejects(select({}, "inspect:dns_record", null), { code: "credential_mismatch" }, "nobody said which zone");
  await assert.rejects(select(null), { code: "credential_unavailable" });
  for (const [name, at] of [["never compared", null], ["compared in the future", NOW + 1], ["compared too long ago", NOW - GRANT_CHECK_SECONDS]] as const) await assert.rejects(select({}, undefined, undefined, at), { code: "permission_missing" }, name);
  // A profile without a credential for the role.
  const none = { ...x.profile, vault: x.profile.vault.filter((v) => v.role !== "reader") };
  await assert.rejects(x.credentials.select(none, RULES.get("inspect:worker")!, null), { code: "credential_unavailable" });
  for (const size of [0, 16, 31, 33]) assert.throws(() => new LocalVault(":memory:", randomBytes(size), x.w.clock), { code: "credential_unavailable" }, String(size));
});

test("each step in the life of a stored credential starts from its own state", async (t) => {
  const x = start(t);
  const { vault, handle } = x;
  const refuse = (work: () => unknown, code: string, name: string) => assert.throws(work, { code }, name);
  const one = vault.stage(x.record, secret()).generation;
  refuse(() => vault.confirmRevoked(handle, one), "credential_changed", "it was not withdrawn");
  refuse(() => vault.activate(handle, one), "permission_missing", "it was not compared");
  vault.checked(handle, one);
  for (const overlap of [-1, 0.5, NaN, Infinity, MAX_OVERLAP_SECONDS + 1]) refuse(() => vault.activate(handle, one, overlap), "credential_mismatch", String(overlap));
  vault.activate(handle, one);
  refuse(() => vault.activate(handle, one), "credential_changed", "it is current already");
  refuse(() => vault.openStaged(handle, one), "credential_changed", "a current one is not opened for a check");
  refuse(() => vault.confirmRevoked(handle, one), "credential_changed", "it is in use");
  for (const work of [() => vault.openStaged(handle, 7), () => vault.checked(handle, 7), () => vault.activate(handle, 7), () => vault.confirmRevoked(handle, 7)]) refuse(work, "credential_unavailable", "nobody stored it");
  vault.withdraw(handle, one);
  refuse(() => vault.checked(handle, one), "credential_revoked", "a comparison does not bring it back");
  refuse(() => vault.activate(handle, one), "credential_changed", "nor does anything else");
  assert.deepEqual(vault.list(handle).map((i) => [i.state, i.revoked]), [["withdrawn", "no"]]);
  vault.confirmRevoked(handle, one);
  assert.deepEqual(vault.unconfirmed(), []);

  // Only a withdrawal of a credential, with its generation, reaches the store.
  const two = vault.stage(x.record, secret()).generation;
  for (const [node, identity] of [["principal", "demo-gefi-agent"], ["approval", `${handle}#${two}`], ["credential", handle], ["credential", `${handle}#`], ["credential", 5]]) {
    await assert.rejects(x.life.revoke({ body: { contract: "gefi.cloudflare.withdrawal.v1", node, identity }, key_id: "operator-key", mac: "" } as never), { code: "document_malformed" }, String(identity));
  }
  assert.equal(x.w.ledger.withdrawn("principal", "demo-gefi-agent"), false);
});

test("a rotation gives running work a minute, and a withdrawal gives it none", async (t) => {
  const x = start(t);
  const [one, two] = [secret(), secret()];
  await x.life.admit(x.record, one);
  await x.life.rotate(x.record, two);
  assert.deepEqual(x.vault.list(x.handle).map((i) => [i.state, i.until]), [["retiring", x.w.now + ROTATION_OVERLAP_SECONDS], ["current", null]]);
  assert.ok(ROTATION_OVERLAP_SECONDS > 30, "longer than any request may take");
  const began = () => x.credentials.lease(x.profile, RULES.get("inspect:worker")!, null, 1);
  (await began()).secret.destroy();
  // The old one is held to every rule that the current one is held to.
  x.world.status = { status: "disabled", expires_at: null };
  x.credentials.forget();
  await assert.rejects(began(), { code: "credential_inactive" });
  x.world.status = { status: "active", expires_at: null };
  await x.life.revoke(x.withdrawal(1));
  await assert.rejects(began(), (error: { code: string }) => ["credential_revoked", "credential_changed"].includes(error.code));
  assert.deepEqual(await x.lease(), { generation: 2, raw: two }, "the new one is not touched");
  // Also when only the ledger knows about the withdrawal, and the vault still holds the token.
  const y = start(t);
  await y.life.admit(y.record, one);
  await y.life.rotate(y.record, two);
  y.w.ledger.withdraw(y.withdrawal(1));
  await assert.rejects(y.credentials.lease(y.profile, RULES.get("inspect:worker")!, null, 1), { code: "credential_revoked" });
});
