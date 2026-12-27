/** Signatures that a verifier cannot forge, receipts, checkpoints, and one whole incident from halt to recovery. integration: mock */
import assert from "node:assert/strict";
import { createHmac, generateKeyPairSync, type KeyObject, sign as signBytes } from "node:crypto";
import { copyFileSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { Checkpoints, examine, readCheckpoints } from "../../audit/checkpoint.ts";
import { checkReceipt, readReceipt, type Receipt, receiptFor } from "../../audit/receipt.ts";
import { backUp, readManifest, restore } from "../../audit/recovery.ts";
import { OperatorActions, readRegister, Register } from "../../audit/register.ts";
import { disagreements, exportChain, gaps } from "../../audit/review.ts";
import { canonical, digest, type Json, sha256 } from "../../policy/canonical.ts";
import { type Key, Keyring, publicKeyOf, signedBytes } from "../../policy/keyring.ts";
import { Ledger } from "../../policy/ledger.ts";
import { HostKeys, HostSigner, type Statement } from "../../policy/signer.ts";
import { KEYS, sign, World } from "./world.ts";

const pair = (): { pem: string; key: KeyObject; signer: HostSigner } => {
  const { privateKey } = generateKeyPairSync("ed25519");
  const signer = new HostSigner("host-key", privateKey.export({ type: "pkcs8", format: "pem" }).toString());
  return { pem: signer.publicKey, key: privateKey, signer };
};
function world(t: TestContext): World {
  const w = new World();
  t.after(() => w.close());
  return w;
}
const signed = (key: KeyObject, keyId: string, body: Json) => ({ body, key_id: keyId, mac: signBytes(null, signedBytes(keyId, body), key).toString("hex") });

test("the move from shared secrets to public keys: both for a time, then only public ones", (t) => {
  const w = world(t);
  const [reviewer, other] = [pair(), pair()];
  const plan = w.plan();
  const approval = w.approval(plan) as unknown as Json;
  const publicKey = (actor: string, role: Key["role"], pem: string): Key => ({ actor, kind: "human", role, alg: "ed25519", publicKey: pem });
  const both = { ...KEYS, "reviewer-pub": publicKey("reviewer-one", "reviewer", reviewer.pem) };
  const during = new Keyring(both);
  assert.deepEqual(during.shared, ["issuer-key", "operator-key", "reviewer-key", "reviewer-two-key"]);
  assert.equal(during.verify(signed(reviewer.key, "reviewer-pub", approval), "reviewer").actor, during.verify(sign("reviewer", approval), "reviewer").actor);
  assert.throws(() => new Keyring(both, { publicOnly: true }), { code: "signature_invalid" });

  const after = new Keyring({ "reviewer-pub": both["reviewer-pub"] }, { publicOnly: true });
  assert.deepEqual(after.shared, []);
  assert.equal(after.verify(signed(reviewer.key, "reviewer-pub", approval), "reviewer").actor, "reviewer-one");
  // Everything that the process holds is public. None of it makes an approval.
  const known = publicKeyOf(reviewer.pem).export({ type: "spki", format: "der" });
  const forged = [known, known.subarray(-32), Buffer.from(reviewer.pem)].map((k) => ({ body: approval, key_id: "reviewer-pub", mac: createHmac("sha256", k).update(signedBytes("reviewer-pub", approval)).digest("hex") }));
  for (const e of [...forged, sign("reviewer", approval), signed(other.key, "reviewer-pub", approval), { ...signed(reviewer.key, "reviewer-pub", approval), key_id: "reviewer-old" }, { ...forged[0]!, mac: "00".repeat(64) }])
    assert.throws(() => after.verify(e, "reviewer"), { code: "signature_invalid" });
  assert.throws(() => after.verify(signed(reviewer.key, "reviewer-pub", approval), "operator"), { code: "signer_role_denied" });
});

test("one person holds one role, whatever the keys and the spelling, and one key belongs to one person", () => {
  const [a, b] = [pair(), pair()];
  const key = (actor: string, role: Key["role"], pem: string, kind: Key["kind"] = "human"): Key => ({ actor, kind, role, alg: "ed25519", publicKey: pem });
  for (const keys of [
    { one: key("someone", "reviewer", a.pem), two: key("someone", "operator", b.pem) }, { one: key("someone", "reviewer", a.pem), two: key("SomeOne", "issuer", b.pem) },
    { one: key("someone", "reviewer", a.pem), two: key("someone-else", "reviewer", a.pem) },
    { one: key("someone", "operator", a.pem, "agent") }, { one: key("someone", "issuer", a.pem, "agent") }, { one: key("someone", "reviewer", a.pem, "service") }, { one: key("someone", "reviewer", a.pem, "agent") },
  ]) assert.throws(() => new Keyring(keys as unknown as Record<string, Key>), { code: "role_separation_violated" });
  assert.doesNotThrow(() => new Keyring({ one: key("someone", "reviewer", a.pem), two: key("someone", "reviewer", b.pem) }));
});

test("a key that proves nothing is not accepted", () => {
  const spki = (hex: string): string => `-----BEGIN PUBLIC KEY-----\n${Buffer.from(`302a300506032b6570032100${hex}`, "hex").toString("base64")}\n-----END PUBLIC KEY-----\n`;
  for (const hex of ["01".padEnd(64, "0"), "00".repeat(32), "ec".padEnd(62, "f") + "7f", "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa", "f0".padEnd(62, "f") + "7f"]) assert.throws(() => publicKeyOf(spki(hex)), { code: "signature_invalid" }, hex);
  const privatePem = (type: "ed25519" | "x25519") => (type === "ed25519" ? generateKeyPairSync("ed25519") : generateKeyPairSync("x25519"));
  assert.throws(() => publicKeyOf(privatePem("ed25519").privateKey.export({ type: "pkcs8", format: "pem" }).toString()), { code: "signature_invalid" });
  const x = privatePem("x25519");
  assert.throws(() => publicKeyOf(x.publicKey.export({ type: "spki", format: "pem" }).toString()), { code: "signature_invalid" });
  assert.throws(() => new HostSigner("host-key", x.privateKey.export({ type: "pkcs8", format: "pem" }).toString()), { code: "signature_invalid" });
  assert.throws(() => publicKeyOf("nothing"), { code: "signature_invalid" });
});

test("a statement of the host is never the signature of an authority, and the other way round", (t) => {
  const w = world(t);
  const { pem, key, signer } = pair();
  const approval = w.approval(w.plan()) as unknown as Json;
  // The same key registered for both, by mistake.
  const keyring = new Keyring({ "host-key": { actor: "reviewer-one", kind: "human", role: "reviewer", alg: "ed25519", publicKey: pem } });
  const s = signer.sign(approval);
  assert.throws(() => keyring.verify({ body: s.body, key_id: s.key_id, mac: s.signature }, "reviewer"), { code: "signature_invalid" });
  const e = signed(key, "host-key", approval);
  const keys = new HostKeys({ "host-key": pem });
  assert.deepEqual(keys.verify(s), approval);
  for (const bad of [{ body: e.body, key_id: e.key_id, signature: e.mac }, { ...s, body: { ...(s.body as object), task: "other" } }, { ...s, key_id: "other" }, { ...s, more: 1 }, null, { ...s, body: 0.5 }]) assert.throws(() => keys.verify(bad), { code: "signature_invalid" });
});

test("a receipt can be checked with a public key and an export, and with nothing else", async (t) => {
  const w = world(t);
  const { pem, key, signer } = pair();
  const keys = new HostKeys({ "host-key": pem });
  const plan = w.plan();
  const approval = w.approve(plan);
  await w.send(w.read());
  assert.equal((await w.send(w.change(plan, approval))).status, "ok");
  const [read, change] = w.ledger.attempts().map((a) => a.attempt) as [string, string];
  const statement = receiptFor(w.ledger, "demo-gefi", change, signer, "mock", w.now);
  const { lines, head } = exportChain(w.ledger.journal, "demo-gefi");
  const receipt = checkReceipt(JSON.parse(JSON.stringify(statement)), keys, lines, head!);
  assert.deepEqual(receipt.approval, { approval_id: approval.approval_id, digest: digest(approval), reviewer: "reviewer-one" });
  assert.deepEqual([receipt.integration, receipt.state, receipt.actor, receipt.plan_digest], ["mock", "succeeded", "demo-gefi-agent", digest(plan)]);
  assert.deepEqual(receipt.events.map((e) => e.event), ["admitted", "dispatched", "finished"]);
  assert.equal(checkReceipt(receiptFor(w.ledger, "demo-gefi", read, signer, "mock", w.now), keys, lines, head!).approval, null);
  for (const id of w.vault.canaries().concat(w.profile().account.id)) assert.ok(!JSON.stringify(statement).includes(id));

  // It still holds after more has happened.
  await w.send(w.read());
  const later = exportChain(w.ledger.journal, "demo-gefi");
  checkReceipt(statement, keys, later.lines, later.head!);
  // The host itself signs something else than what its chain says.
  const lie = (edit: Partial<{ [K in keyof Receipt]: unknown }>): Statement => signer.sign({ ...(receipt as object), ...edit } as unknown as Json);
  const e = receipt.events;
  const contradictions: Partial<{ [K in keyof Receipt]: unknown }>[] = [{ events: [e[1], e[0], e[2]] }, { events: [e[0], e[2], e[1]] }, { events: [e[0], e[1], e[1], e[2]] }, { events: [e[0], e[2]] }, { events: e.slice(1) }, { events: [e[0]] }, { events: e.slice(0, 2) }, { approval: null }, { head: { ...receipt.head, seq: 1 } }, { events: [{ ...e[0]!, outcome: "denied" }, ...e.slice(1)] }];
  for (const edit of contradictions) assert.throws(() => readReceipt(lie(edit), keys), { code: "integrity_failed" }, JSON.stringify(edit).slice(0, 60));
  for (const edit of [{ actor: "demo-two-agent" }, { task: "task-two" }, { environment: "prod" }, { target: null }, { operation: "retire" }, { profile_digest: digest(1) }, { plan_digest: digest(1) }, { epoch: 9 }, { project: "demo-two" }, { approval: { ...receipt.approval!, reviewer: "reviewer-two" } }, { approval: { ...receipt.approval!, approval_id: "approval-x" } },
    { events: [e[0], { ...e[1]!, at: 1 }, e[2]] }, { head: { ...receipt.head, digest: digest(1) } }, { head: { ...receipt.head, seq: 9999 } }, { attempt: read }]) {
    assert.doesNotThrow(() => readReceipt(lie(edit), keys));
    assert.throws(() => checkReceipt(lie(edit), keys, lines, head!), { code: "integrity_failed" }, JSON.stringify(edit).slice(0, 60));
  }
  assert.throws(() => checkReceipt(statement, keys, lines, digest(1)), { code: "integrity_failed" });
  assert.throws(() => readReceipt({ body: receipt, key_id: "host-key", signature: signBytes(null, Buffer.from(canonical(receipt)), key).toString("hex") }, keys), { code: "signature_invalid" });
  assert.throws(() => receiptFor(w.ledger, "demo-two", change, signer, "mock", w.now), { code: "attempt_unknown" });
});

/** Change a copy of the ledger behind its back, as somebody with write access to the file could. */
function damaged(w: World, name: string, work: (db: DatabaseSync) => void): string {
  const path = join(w.dir, `${name}.sqlite`);
  w.ledger.copyTo(path);
  const db = new DatabaseSync(path);
  const triggers = db.prepare("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'audit'").all();
  for (const { name: n } of triggers) db.exec(`DROP TRIGGER ${String(n)}`);
  work(db);
  for (const { sql } of triggers) db.exec(String(sql));
  db.close();
  return path;
}
/** Write a chain anew from one event on, with correct digests. The chain alone cannot show this. */
function rewrite(db: DatabaseSync, chain: string, from: number, edit: (body: any) => void): void {
  let previous: string | null = null;
  for (const { seq, body, digest: old } of db.prepare("SELECT seq, body, digest FROM audit WHERE chain = ? ORDER BY seq").all(chain)) {
    if (Number(seq) < from) { previous = String(old); continue; }
    const b = JSON.parse(String(body));
    if (Number(seq) === from) edit(b);
    b.previous = previous;
    previous = sha256(canonical(b));
    db.prepare("UPDATE audit SET body = ?, digest = ? WHERE chain = ? AND seq = ?").run(canonical(b), previous, chain, seq!);
  }
}

test("damage that a hash chain cannot show is found with the signed checkpoints", async (t) => {
  const w = world(t);
  const { pem, signer } = pair();
  const keys = new HostKeys({ "host-key": pem });
  const file = join(w.dir, "checkpoints.jsonl");
  const points = new Checkpoints(file, signer, keys, null, w.clock);
  await w.send(w.read());
  points.record(w.ledger, null);
  const first = w.ledger.journal.head("demo-gefi")!.seq;
  await w.send(w.read());
  const noted = points.record(w.ledger, null);
  const top = w.ledger.journal.head("demo-gefi")!.seq;
  await w.send(w.read());
  assert.deepEqual(examine(w.ledger.path, points.all()), { state: "intact", unsigned: 3, problems: [] });
  assert.deepEqual(examine(w.ledger.path, []).problems, []);

  const chain = "demo-gefi";
  const cases: [string, (db: DatabaseSync) => void, object, boolean][] = [
    ["the end is cut off", (db) => db.exec(`DELETE FROM audit WHERE chain = '${chain}' AND seq > ${top - 1}`), { chain, kind: "cut", good_to: first, lost: top - first }, true],
    ["a chain is written anew", (db) => rewrite(db, chain, first + 1, (b) => void (b.actor = "somebody-else")), { chain, kind: "rewritten", good_to: first, lost: top - first }, true],
    ["a chain is gone", (db) => db.exec(`DELETE FROM audit WHERE chain = '${chain}'`), { chain, kind: "missing", good_to: 0, lost: top }, true],
    ["an event is edited", (db) => db.exec(`UPDATE audit SET body = replace(body, 'demo-gefi-agent', 'somebody') WHERE chain = '${chain}' AND seq = ${top}`), { chain, kind: "damaged", good_to: first, lost: top - first }, false],
  ];
  for (const [name, work, problem, opens] of cases) {
    const path = damaged(w, name.replaceAll(" ", "-"), work);
    const found = examine(path, points.all());
    assert.deepEqual(found.problems, [problem], name);
    // The ledger itself notices only what breaks the chain. The checkpoints are what finds the rest.
    const open = () => { const l = new Ledger(path, w.keyring, w.clock); t.after(() => l.close()); return l; };
    if (!opens) assert.throws(open, { code: "integrity_failed" });
    else assert.throws(() => points.record(open(), null), { code: "integrity_failed" }, "and it is not signed as the new truth");
  }
  const bare = join(w.dir, "bare.sqlite");
  w.ledger.copyTo(bare);
  const db = new DatabaseSync(bare);
  db.exec("DROP TRIGGER audit_no_delete");
  db.close();
  assert.deepEqual(examine(bare, points.all()).problems.map((p) => p.kind), ["unprotected"]);
  writeFileSync(bare, "nothing");
  for (const path of [bare, join(w.dir, "none.sqlite")]) assert.equal(examine(path, []).problems[0]!.kind, "unreadable");
  assert.ok(!existsSync(join(w.dir, "none.sqlite")), "looking creates nothing");

  // The checkpoints themselves.
  assert.equal(readCheckpoints(file, keys, noted).length, 2);
  const raw = readFileSync(file, "utf8");
  const [one, two] = raw.trimEnd().split("\n") as [string, string];
  const other = pair();
  for (const [name, text, code] of [["cut", `${one}\n`, "register_required"], ["cut inside a line", raw.slice(0, -9), "integrity_failed"], ["the first is gone", `${two}\n`, "integrity_failed"], ["edited", raw.replace('"epoch":2', '"epoch":3'), "signature_invalid"], ["empty", "", "register_required"]] as const) {
    writeFileSync(file, text);
    assert.throws(() => readCheckpoints(file, keys, noted), { code }, name);
  }
  writeFileSync(file, raw);
  assert.throws(() => readCheckpoints(file, new HostKeys({ "host-key": other.pem }), noted), { code: "signature_invalid" });
  assert.throws(() => new Checkpoints(join(w.dir, "c2.jsonl"), signer, new HostKeys({ "host-key": other.pem }), null, w.clock).record(w.ledger, null), { code: "signature_invalid" });
});

test("drill: an incident from the halt to normal work, with a damaged ledger on the way", async (t) => {
  const w = world(t);
  const { pem, signer } = pair();
  const keys = new HostKeys({ "host-key": pem });
  const at = (name: string): string => join(w.dir, name);
  const register = new Register(at("register.jsonl"), null, w.clock);
  register.note("epoch", String(w.ledger.status().epoch));
  const operator = new OperatorActions(w.ledger, register);
  const points = new Checkpoints(at("checkpoints.jsonl"), signer, keys, null, w.clock);
  const plan = w.plan();
  const waiting = w.approve(plan);
  await w.send(w.read());
  const backup = backUp(w.ledger, at("backup"), register.entries(), w.now);
  points.record(w.ledger, register.head);
  await w.send(w.read());
  w.now += 60;

  // 1. The halt needs no key and stops everything, also what was approved.
  w.ledger.engageHalt();
  const calls = w.provider.touched;
  for (const r of [w.read(), w.change(plan, waiting)]) assert.equal((await w.send(r)).reason, "halted");
  assert.throws(() => w.ledger.recordApproval(sign("reviewer", w.approval(plan))), { code: "halted" });
  // 2. Withdrawals work during the halt.
  operator.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "principal", identity: "demo-two-agent" }));
  const noted = points.record(w.ledger, register.head);
  // 3. Only an operator ends a halt, and only this one.
  const release = (signer: "operator" | "reviewer" | "issuer", seq: number) => () => w.ledger.releaseHalt(sign(signer, { contract: "gefi.cloudflare.halt-release.v1", halt_seq: seq }));
  const { halt_seq } = w.ledger.status();
  for (const who of ["reviewer", "issuer"] as const) assert.throws(release(who, halt_seq), { code: "signer_role_denied" });
  assert.throws(release("operator", halt_seq - 1), { code: "halt_release_invalid" });

  // 4. The file turns out to be damaged. It is examined, not repaired.
  const broken = damaged(w, "broken", (db) => db.exec("UPDATE audit SET body = replace(body, 'demo-gefi-agent', 'somebody') WHERE chain = 'demo-gefi' AND seq = 3"));
  assert.throws(() => new Ledger(broken, w.keyring, w.clock), { code: "integrity_failed" });
  assert.equal(examine(broken, readCheckpoints(at("checkpoints.jsonl"), keys, noted)).problems[0]!.chain, "demo-gefi");
  w.ledger.close();
  // 5. The backup is put in its place. It comes up halted, with the withdrawal.
  const entries = readRegister(register.path, register.head);
  const restored = restore(at("backup"), backup, at("new.sqlite"), entries, w.keyring, w.clock);
  assert.deepEqual([restored.withdrawals_replayed, restored.integration], [1, "mock"]);
  w.adopt(new Ledger(at("new.sqlite"), w.keyring, w.clock));
  assert.equal((await w.send(w.read())).reason, "halted");
  // 6. What the restore lost is on record, and is not signed away silently.
  const lost = examine(w.ledger.path, points.all());
  assert.ok(lost.problems.some((p) => p.chain === "demo-gefi" && p.lost > 0));
  assert.throws(() => points.record(w.ledger, register.head), { code: "integrity_failed" });
  const manifest = readManifest(at("backup"), backup);
  assert.throws(() => points.record(w.ledger, register.head, { ...manifest, chains: [{ chain: "demo-gefi", head: digest("other") }] }), { code: "backup_invalid" });
  points.record(w.ledger, register.head, manifest);
  assert.deepEqual(examine(w.ledger.path, points.all()).problems, []);
  // From here on it is watched as before.
  const cut = damaged(w, "cut-again", (db) => db.exec("DELETE FROM audit WHERE chain = 'demo-gefi' AND seq > 2"));
  assert.equal(examine(cut, points.all()).state, "damaged");

  // 7. Work starts again with new profiles and new approvals only.
  const end = new OperatorActions(w.ledger, register).release(sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: w.ledger.status().halt_seq }));
  assert.ok(end.epoch > restored.minimum_epoch);
  assert.equal((await w.send(w.read())).reason, "profile_unknown");
  for (const p of w.profiles.values()) w.ledger.activateProfile(sign("issuer", p));
  assert.equal((await w.send(w.change(plan, waiting))).reason, "epoch_stale");
  assert.equal(w.provider.touched, calls, "until here nobody was contacted");
  assert.equal((await w.send(w.read())).status, "ok");
  assert.equal((await w.send(w.read({}, "demo-two"), w.context("demo-two"))).reason, "principal_revoked");
  assert.equal((await w.send(w.change(plan, w.approve(plan)))).status, "ok");
  assert.deepEqual([...gaps(w.ledger), ...disagreements(w.ledger)], []);
  copyFileSync(at("checkpoints.jsonl"), at("kept.jsonl"));
});
