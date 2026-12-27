/** Each rule of the four hash chains, broken alone: everything else about the forged chain is right. integration: mock */
import assert from "node:assert/strict";
import { generateKeyPairSync, randomUUID } from "node:crypto";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { Checkpoints, readCheckpoints } from "../../audit/checkpoint.ts";
import { backUp, readManifest } from "../../audit/recovery.ts";
import { readRegister, Register } from "../../audit/register.ts";
import { exportChain, verifyExport } from "../../audit/review.ts";
import { canonical, digest, sha256 } from "../../policy/canonical.ts";
import { Ledger } from "../../policy/ledger.ts";
import { HostKeys, HostSigner } from "../../policy/signer.ts";
import { World } from "./world.ts";

function world(t: TestContext): World {
  const w = new World();
  t.after(() => w.close());
  return w;
}
type Link = { seq: number; previous: string | null; [key: string]: unknown };
/** Three ways to break a chain that its last digest does not show. Each link behind the broken one is made anew. */
const BREAKS: Record<string, (link: Link, i: number) => void> = {
  "a number is left out": (link, i) => { if (i >= 1) link.seq++; },
  "a link names another one before it": (link, i) => { if (i === 1) link.previous = digest("elsewhere"); },
  "the first link has one before it": (link, i) => { if (i === 0) link.previous = digest("elsewhere"); },
};
function forge(links: readonly Link[], edit: (link: Link, i: number) => void): Link[] {
  let previous: string | null = null;
  return links.map((link, i) => {
    const made = { ...link, previous };
    edit(made, i);
    previous = digest(made);
    return made;
  });
}
const text = (links: readonly unknown[]): string => links.map((l) => `${canonical(l as never)}\n`).join("");

test("a register is whole only when every link fits", (t) => {
  const w = world(t);
  const path = join(w.dir, "register.jsonl");
  const register = new Register(path, null, w.clock);
  for (const id of ["one", "two", "three"]) register.note("principal", id);
  const links = register.entries() as unknown as Link[];
  const read = (content: string, head: string | null) => () => { writeFileSync(path, content); return readRegister(path, head); };
  assert.equal(read(text(forge(links, () => undefined)), register.head)().length, 3);
  for (const [name, edit] of Object.entries(BREAKS)) {
    const forged = forge(links, edit);
    assert.throws(read(text(forged), digest(forged.at(-1))), { code: "integrity_failed" }, name);
  }
  assert.throws(read(text(links).replace('{"', '{ "'), register.head), { code: "integrity_failed" }, "another spelling of the same entry");
  assert.throws(read("", register.head), { code: "register_required" });
  assert.throws(read(text(links), null), { code: "register_required" }, "a register that nobody noted is not empty");
});

test("an export is whole only when every link fits", async (t) => {
  const w = world(t);
  await w.send(w.read());
  const { lines, head } = exportChain(w.ledger.journal, "demo-gefi");
  const links = w.events() as unknown as Link[];
  assert.equal(verifyExport(text(forge(links, () => undefined)), head!).length, links.length);
  for (const [name, edit] of Object.entries(BREAKS)) {
    const forged = forge(links, edit);
    assert.throws(() => verifyExport(text(forged), digest(forged.at(-1))), { code: "integrity_failed" }, name);
  }
  assert.throws(() => verifyExport(lines.replace('{"', '{ "'), head!), { code: "integrity_failed" });
});

test("a signature does not make a broken row of checkpoints whole", async (t) => {
  const w = world(t);
  const signer = new HostSigner("host-key", generateKeyPairSync("ed25519").privateKey.export({ type: "pkcs8", format: "pem" }).toString());
  const keys = new HostKeys({ "host-key": signer.publicKey });
  const path = join(w.dir, "checkpoints.jsonl");
  const points = new Checkpoints(path, signer, keys, null, w.clock);
  for (let i = 0; i < 3; i++) { await w.send(w.read()); points.record(w.ledger, null); }
  const links = points.all() as unknown as Link[];
  const read = (made: readonly Link[]) => () => { writeFileSync(path, text(made.map((m) => signer.sign(m as never)))); return readCheckpoints(path, keys, digest(made.at(-1))); };
  assert.equal(read(forge(links, () => undefined))().length, 3);
  for (const [name, edit] of Object.entries(BREAKS)) assert.throws(read(forge(links, edit)), { code: "integrity_failed" }, name);
});

test("a ledger does not open when one rule of a chain is broken, also with correct digests", async (t) => {
  const w = world(t);
  await w.send(w.read());
  const chain = "demo-gefi";
  const open = (work: (db: DatabaseSync, write: (links: readonly Link[]) => void) => void): (() => void) => {
    const path = join(w.dir, `${randomUUID()}.sqlite`);
    w.ledger.copyTo(path);
    const db = new DatabaseSync(path);
    const triggers = db.prepare("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'audit'").all();
    for (const { name } of triggers) db.exec(`DROP TRIGGER ${String(name)}`);
    work(db, (links) => links.forEach((link, i) => db.prepare("UPDATE audit SET body = ?, digest = ? WHERE chain = ? AND seq = ?").run(canonical(link as never), digest(link), chain, i + 1)));
    for (const { sql } of triggers) db.exec(String(sql));
    db.close();
    return () => new Ledger(path, w.keyring, w.clock).close();
  };
  const links = w.events() as unknown as Link[];
  assert.doesNotThrow(open((_db, write) => write(forge(links, () => undefined))));
  for (const [name, edit] of Object.entries(BREAKS)) assert.throws(open((_db, write) => write(forge(links, edit))), { code: "integrity_failed" }, name);
  assert.throws(open((_db, write) => write(forge(links, (link, i) => { if (i === 1) link["chain"] = "demo-two"; }))), { code: "integrity_failed" }, "an event of another project");
  assert.throws(open((db) => db.prepare("UPDATE audit SET seq = seq + 1 WHERE chain = ? AND seq = ?").run(chain, links.length)), { code: "integrity_failed" }, "a row with another number than its event");
  assert.throws(open((db) => db.prepare("UPDATE audit SET body = 'x', digest = ? WHERE chain = ? AND seq = 1").run(sha256("x"), chain)), { code: "integrity_failed" }, "no JSON");
});

test("evidence that was edited is not shown", async (t) => {
  const w = world(t);
  await w.send(w.read());
  const id = w.events().at(-1)!.response_digest!;
  const db = new DatabaseSync(w.ledger.path);
  db.prepare("UPDATE evidence SET body = '{}' WHERE digest = ?").run(id);
  db.close();
  assert.throws(() => w.ledger.journal.evidence("demo-gefi", id, w.now), { code: "integrity_failed" });
});

test("a backup goes to a new place, and holds its two files and nothing else", (t) => {
  const w = world(t);
  const folder = join(w.dir, "backup");
  const noted = backUp(w.ledger, folder, [], w.now);
  assert.throws(() => backUp(w.ledger, folder, [], w.now), { code: "restore_target_exists" });
  const empty = join(w.dir, "empty");
  mkdirSync(empty);
  assert.throws(() => backUp(w.ledger, empty, [], w.now), { code: "restore_target_exists" });
  assert.ok(!existsSync(join(empty, "manifest.json")));
  assert.ok(readManifest(folder, noted));
  writeFileSync(join(folder, "notes.txt"), "x");
  assert.throws(() => readManifest(folder, noted), { code: "backup_invalid" });
});
