/** Two processes that write the same register or the same file of checkpoints. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { generateKeyPairSync } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import { Checkpoints, readCheckpoints } from "../../audit/checkpoint.ts";
import { alone } from "../../audit/lines.ts";
import { readRegister, Register } from "../../audit/register.ts";
import { HostKeys, HostSigner } from "../../policy/signer.ts";
import { World } from "./world.ts";

function world(t: TestContext): World {
  const w = new World();
  t.after(() => w.close());
  return w;
}

test("an entry of another process is taken in, and never overwritten or doubled", (t) => {
  const w = world(t);
  const path = join(w.dir, "two.jsonl");
  const [a, b] = [new Register(path, null, w.clock), new Register(path, null, w.clock)];
  a.note("principal", "one");
  const second = b.note("principal", "two");
  assert.equal(a.note("principal", "two"), second, "a known item adds nothing, whoever noted it");
  const last = a.note("principal", "three");
  assert.equal(a.head, last);
  assert.deepEqual(readRegister(path, last).map((e) => [e.seq, e.item.identity]), [[1, "one"], [2, "two"], [3, "three"]]);
  // A file that no longer holds what this process saw is not continued.
  const text = readFileSync(path, "utf8");
  writeFileSync(path, text.slice(0, text.indexOf("\n") + 1));
  assert.throws(() => a.note("principal", "four"), { code: "register_required" });
});

test("checkpoints of two writers form one chain", (t) => {
  const w = world(t);
  const { publicKey, privateKey } = generateKeyPairSync("ed25519");
  const keys = new HostKeys({ "host-key": publicKey.export({ type: "spki", format: "pem" }).toString() });
  const signer = new HostSigner("host-key", privateKey.export({ type: "pkcs8", format: "pem" }).toString());
  const path = join(w.dir, "points.jsonl");
  const [a, b] = [0, 1].map(() => new Checkpoints(path, signer, keys, null, w.clock)) as [Checkpoints, Checkpoints];
  a.record(w.ledger, null);
  b.record(w.ledger, null);
  const last = a.record(w.ledger, null);
  assert.deepEqual(readCheckpoints(path, keys, last).map((p) => p.seq), [1, 2, 3]);
  assert.equal(a.all().length, 3);
});

test("many processes at once leave a whole register", async (t) => {
  const w = world(t);
  const path = join(w.dir, "many.jsonl");
  const code = `const { Register } = await import(${JSON.stringify(new URL("../../audit/register.ts", import.meta.url).href)});
    const r = new Register(process.argv[1], undefined, () => 1);
    for (let i = 0; i < 15; i++) r.note("principal", process.argv[2] + "-" + i);`;
  const ends = await Promise.all(["a", "b", "c", "d"].map((name) => new Promise<number | null>((done) => {
    spawn(process.execPath, ["--experimental-strip-types", "--input-type=module", "-e", code, path, name], { cwd: fileURLToPath(new URL("../..", import.meta.url)), stdio: "ignore" }).on("exit", done);
  })));
  assert.deepEqual(ends, [0, 0, 0, 0]);
  const entries = readRegister(path, undefined);
  assert.equal(entries.length, 60);
  assert.equal(new Set(entries.map((e) => e.item.identity)).size, 60);
});

test("while another process holds the lock nothing is written, and its end frees it", (t) => {
  const w = world(t);
  const path = join(w.dir, "held.jsonl");
  const holder = new DatabaseSync(`${path}.lock`);
  holder.exec("BEGIN EXCLUSIVE");
  assert.throws(() => alone(path, () => assert.fail("it must not run"), 50), { code: "internal" });
  holder.close();
  assert.equal(alone(path, () => 7, 50), 7);
  assert.throws(() => alone(path, () => { throw new Error("x"); }, 50), /x/);
  assert.equal(alone(path, () => 8, 50), 8, "a failure frees it too");
});
