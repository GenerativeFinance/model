/** The archive against everything that somebody could do to it, by this package's reader and by an independent one. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { generateKeyPairSync } from "node:crypto";
import { appendFileSync, cpSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { checkArchive, checkArchives, continues, exportHead, makeArchive } from "../../audit/archive.ts";
import { Checkpoints } from "../../audit/checkpoint.ts";
import { append, dropUnfinished } from "../../audit/lines.ts";
import { publishFolder, publishLedger, staged } from "../../audit/publication.ts";
import { backUp, readManifest, restore } from "../../audit/recovery.ts";
import { OperatorActions, readRegister, Register } from "../../audit/register.ts";
import { canonical, digest, sha256, strictParse } from "../../policy/canonical.ts";
import { parseProfile } from "../../identity/profile.ts";
import { Ledger } from "../../policy/ledger.ts";
import { HostKeys, HostSigner } from "../../policy/signer.ts";
import { readCheckpoints } from "../../audit/checkpoint.ts";
import { profileOf, World } from "./world.ts";

const MODEL = join(import.meta.dirname, "../../../../src/gefi_model/policy/archive.py");
/** The independent reader needs Python 3.12 with this repository's package. Elsewhere it is not run. */
const python = (() => {
  const program = [process.env["GEFI_PYTHON"], join(import.meta.dirname, "../../../../.venv/bin/python")].find((p) => p && existsSync(p));
  return existsSync(MODEL) ? program : undefined;
})();

function start(t: TestContext) {
  const w = new World();
  t.after(() => w.close());
  const { publicKey, privateKey } = generateKeyPairSync("ed25519");
  const signer = new HostSigner("host-key", privateKey.export({ type: "pkcs8", format: "pem" }).toString());
  const keys = new HostKeys({ "host-key": publicKey.export({ type: "spki", format: "pem" }).toString() });
  const raw = publicKey.export({ type: "spki", format: "der" }).subarray(-32).toString("hex");
  const path = join(w.dir, "points.jsonl");
  const points = new Checkpoints(path, signer, keys, null, w.clock);
  let noted: string | null = null;
  const record = (manifest = null as Parameters<Checkpoints["record"]>[2]): string => (noted = points.record(w.ledger, null, manifest));
  const make = (name: string, previous: string | null = null): { folder: string; noted: string } => {
    const folder = join(w.dir, name);
    return { folder, noted: makeArchive(w.ledger, { path, keys, noted }, signer, folder, previous, "mock", w.now) };
  };
  return { w, signer, keys, raw, path, points, record, make };
}
const peer = (folder: string, raw: string, noted: string): { state: string; problems: { kind: string; about: string }[] } => {
  try {
    return JSON.parse(execFileSync(python!, ["-m", "gefi_model.policy.archive", folder, "host-key", raw, noted], { encoding: "utf8" })) as never;
  } catch (error) {
    return JSON.parse((error as { stdout: string }).stdout) as never;
  }
};

test("each damage of an archive is named", (t) => damaged(t, false));
// Without Python this must show up as a skipped test, and not as a passed one.
test("a second reader in Python finds the same damage", { skip: python ? false : "not_run: no Python environment of the model repository" }, (t) => damaged(t, true));

async function damaged(t: TestContext, second: boolean): Promise<void> {
  const x = start(t);
  await x.w.send(x.w.read());
  x.record();
  await x.w.send(x.w.read());
  x.record();
  await x.w.send(x.w.read());
  const { folder, noted } = x.make("one");
  const whole = checkArchive(folder, x.keys);
  assert.deepEqual([whole.problems, whole.digest, whole.archive!.integration], [[], noted, "mock"]);
  assert.equal(whole.unsigned, 3, "events behind the last checkpoint are counted");

  const events = "chain-demo-gefi.jsonl";
  const lines = (at: string): string[] => readFileSync(join(at, events), "utf8").trimEnd().split("\n");
  /** Someone with the host's key makes the manifest fit again. Then only the checkpoints speak. */
  const refit = (at: string, edit: (a: any) => void = () => {}): void => {
    const body = structuredClone(whole.archive) as any;
    for (const file of body.files) { const raw = readFileSync(join(at, file.name)); Object.assign(file, { sha256: sha256(raw), bytes: raw.length }); }
    edit(body);
    writeFileSync(join(at, "manifest.json"), canonical(x.signer.sign(body)));
  };
  const chainOf = (made: readonly string[]) => (a: any) => Object.assign(a.chains.find((c: any) => c.chain === "demo-gefi"), { events: made.length, head: sha256(made.at(-1)!) });
  const anew = (from: number, all: string[]): string[] => all.reduce<string[]>((out, line, i) => {
    const e = strictParse(line) as Record<string, unknown>;
    return [...out, canonical(i < from ? e : { ...e, previous: i === 0 ? null : sha256(out[i - 1]!), actor: i === from ? "somebody" : e["actor"] })];
  }, []);
  const put = (at: string, made: readonly string[]): void => writeFileSync(join(at, events), `${made.join("\n")}\n`);
  const cases: [string, (at: string) => void, string[]][] = [
    ["nothing", () => {}, []],
    ["one byte", (at) => put(at, lines(at).map((l, i) => (i === 1 ? l.replace("demo-gefi-agent", "demo-gefi-agenT") : l))), [`file ${events}`]],
    ["the end is cut", (at) => put(at, lines(at).slice(0, -1)), [`file ${events}`]],
    ["a file is gone", (at) => rmSync(join(at, "checkpoints.jsonl")), ["file checkpoints.jsonl"]],
    ["a file more", (at) => writeFileSync(join(at, "notes.txt"), "x"), ["file notes.txt"]],
    ["a link in place of a file", (at) => { cpSync(join(at, events), join(x.w.dir, "elsewhere")); rmSync(join(at, events)); symlinkSync(join(x.w.dir, "elsewhere"), join(at, events)); }, [`file ${events}`]],
    ["no manifest", (at) => rmSync(join(at, "manifest.json")), ["manifest manifest.json"]],
    ["a manifest without a valid signature", (at) => writeFileSync(join(at, "manifest.json"), readFileSync(join(at, "manifest.json"), "utf8").replace('"epoch":2', '"epoch":3')), ["manifest manifest.json"]],
    ["a statement of another kind", (at) => writeFileSync(join(at, "manifest.json"), readFileSync(x.path, "utf8").split("\n")[0]!), ["manifest manifest.json"]],
    ["signed again, with a cut chain", (at) => { const made = lines(at).slice(0, 2); put(at, made); refit(at, chainOf(made)); }, ["cut demo-gefi"]],
    ["signed again, with a chain written anew", (at) => { const made = anew(1, lines(at)); put(at, made); refit(at, chainOf(made)); }, ["rewritten demo-gefi"]],
    ["signed again, with a gap", (at) => { const made = lines(at).toSpliced(1, 1); put(at, made); refit(at, chainOf(made)); }, ["chain demo-gefi"]],
    ["signed again, with a wrong number of events", (at) => refit(at, (a) => void a.chains.find((c: any) => c.chain === "demo-gefi").events++), ["chain demo-gefi"]],
    ["signed again, without a chain", (at) => { rmSync(join(at, events)); refitWithout(at); }, ["cut demo-gefi"]],
    ["signed again, with fewer checkpoints", (at) => { writeFileSync(join(at, "checkpoints.jsonl"), `${readFileSync(join(at, "checkpoints.jsonl"), "utf8").split("\n")[0]}\n`); refit(at); }, ["checkpoints checkpoints.jsonl"]],
    ["signed again, with another number of checkpoints", (at) => refit(at, (a) => void a.checkpoints.count++), ["checkpoints checkpoints.jsonl"]],
    ["signed again, with a chain under another name", (at) => refitAs(at, "demo-other"), ["chain demo-other", "cut demo-gefi"]],
    ["signed again, with a file that is not listed", (at) => refit(at, (a) => void a.files.pop()), ["manifest files"]],
  ];
  function refitAs(at: string, chain: string): void {
    const body = structuredClone(whole.archive) as any;
    const name = `chain-${chain}.jsonl`;
    renameSync(join(at, events), join(at, name));
    body.chains.find((c: any) => c.chain === "demo-gefi").chain = chain;
    body.files.find((f: any) => f.name === events).name = name;
    for (const [list, key] of [[body.chains, "chain"], [body.files, "name"]]) list.sort((a: any, b: any) => (a[key] < b[key] ? -1 : 1));
    writeFileSync(join(at, "manifest.json"), canonical(x.signer.sign(body)));
  }
  function refitWithout(at: string): void {
    const body = structuredClone(whole.archive) as any;
    body.chains = body.chains.filter((c: any) => c.chain !== "demo-gefi");
    body.files = body.files.filter((f: any) => f.name !== events);
    writeFileSync(join(at, "manifest.json"), canonical(x.signer.sign(body)));
  }
  for (const [name, damage, expected] of cases) {
    const at = join(x.w.dir, `copy ${name}`);
    cpSync(folder, at, { recursive: true });
    damage(at);
    const found = checkArchive(at, x.keys);
    const said = found.problems.map((p) => `${p.kind} ${p.about}`);
    // Whoever lists another set of files also leaves a file without a digest.
    assert.deepEqual(name.endsWith("not listed") ? said.slice(0, 1) : said, expected, name);
    if (!second) continue;
    const other = peer(at, x.raw, found.digest ?? noted);
    assert.deepEqual([other.state, other.problems.map((p) => `${p.kind} ${p.about}`)], [expected.length ? "failed" : "passed", expected], `${name}: the independent reader`);
  }
  if (second) assert.deepEqual(peer(folder, x.raw, "0".repeat(64)).problems, [{ kind: "manifest", about: "not the one that was noted" }]);
  const stranger = generateKeyPairSync("ed25519").publicKey.export({ type: "spki", format: "pem" }).toString();
  assert.equal(checkArchive(folder, new HostKeys({ "host-key": stranger })).problems[0]!.kind, "manifest");
  const all = readFileSync(join(folder, events), "utf8");
  for (const secret of x.w.vault.canaries()) assert.ok(!all.includes(secret));
}

test("an archive is made whole or not at all", async (t) => {
  const x = start(t);
  await x.w.send(x.w.read());
  const { folder } = x.make("one");
  assert.deepEqual(checkArchive(folder, x.keys).archive!.checkpoints, { count: 0, head: null });
  assert.throws(() => x.make("one"), { code: "restore_target_exists" });
  x.record();
  appendFileSync(x.path, "cut");
  assert.throws(() => x.make("two"), { code: "integrity_failed" });
  assert.equal(existsSync(join(x.w.dir, "two")), false);
  assert.ok(readdirSync(x.w.dir).every((name) => !name.startsWith(".gefi-audit-")));
  // Leftovers of a crash are not taken over.
  mkdirSync(join(x.w.dir, ".three.partial"));
  writeFileSync(join(x.w.dir, ".three.partial", "old"), "x");
  dropUnfinished(x.path, (p) => readCheckpoints(p, x.keys, undefined));
  assert.deepEqual(checkArchive(x.make("three").folder, x.keys).problems, []);
  assert.equal(readFileSync(join(x.w.dir, ".three.partial", "old"), "utf8"), "x");
});

test("competing publishers use separate staging and preserve the first complete result", (t) => {
  const { w } = start(t);
  const archive = join(w.dir, "archive");
  staged(archive, (first) => staged(archive, (second) => {
    assert.notEqual(first, second);
    writeFileSync(join(first, "file"), "first");
    writeFileSync(join(second, "file"), "second");
    publishFolder(first, archive);
    assert.throws(() => publishFolder(second, archive), { code: "restore_target_exists" });
  }));
  assert.equal(readFileSync(join(archive, "file"), "utf8"), "first");

  const restored = join(w.dir, "restored.sqlite");
  staged(restored, (first) => staged(restored, (second) => {
    const one = join(first, "state");
    const two = join(second, "state");
    writeFileSync(one, "first");
    writeFileSync(two, "second");
    publishLedger(one, restored);
    assert.throws(() => publishLedger(two, restored), { code: "restore_target_exists" });
  }));
  assert.equal(readFileSync(restored, "utf8"), "first");
  assert.ok(readdirSync(w.dir).every((name) => !name.startsWith(".gefi-audit-")));
});

test("a row of archives shows a missing one, a changed past and a restore", async (t) => {
  const x = start(t);
  await x.w.send(x.w.read());
  x.record();
  const one = x.make("one");
  await x.w.send(x.w.read());
  x.record();
  const two = x.make("two", one.noted);
  await x.w.send(x.w.read());
  const three = x.make("three", two.noted);
  const row = [one, two, three].map((a) => a.folder);
  const kinds = (folders: string[], noted: string): string[] => checkArchives(folders, x.keys, noted).map((p) => `${p.kind} ${p.about}`);
  assert.deepEqual(kinds(row, three.noted), []);
  assert.deepEqual(kinds([one.folder, three.folder], three.noted), ["manifest three: previous"]);
  assert.deepEqual(kinds([one.folder, two.folder], three.noted), ["manifest the last archive is not the one that was noted"]);
  assert.deepEqual(kinds([], three.noted).length, 1);
  assert.deepEqual(kinds([two.folder, three.folder], three.noted), ["manifest two: previous"]);

  // After a restore the chains are shorter. Without a word about it, that is a cut.
  const register = new Register(join(x.w.dir, "register.jsonl"), null, x.w.clock);
  const manifest = backUp(x.w.ledger, join(x.w.dir, "backup"), register.entries(), x.w.now);
  await x.w.send(x.w.read());
  await x.w.send(x.w.read());
  // This chain begins after the backup, so the restore removes it as a whole.
  x.w.activate(parseProfile(profileOf("demo-ten")));
  x.record();
  const four = x.make("four", three.noted);
  const target = join(x.w.dir, "restored.sqlite");
  restore(join(x.w.dir, "backup"), manifest, target, register.entries(), x.w.keyring, x.w.clock);
  const ledger = new Ledger(target, x.w.keyring, x.w.clock);
  x.w.ledger.close();
  x.w.adopt(ledger);
  assert.throws(() => x.make("silent", four.noted), { code: "integrity_failed" }, "the checkpoints contradict it");
  x.record(readManifest(join(x.w.dir, "backup"), manifest));
  const five = x.make("five", four.noted);
  assert.deepEqual(kinds([...row, four.folder, five.folder], five.noted), []);
  const chains = (folder: string) => checkArchive(folder, x.keys).archive!.chains.map((c) => c.chain);
  assert.deepEqual([chains(four.folder).includes("demo-ten"), chains(five.folder).includes("demo-ten")], [true, false]);
});

test("a head that somebody else keeps shows whether the checkpoints still continue it", async (t) => {
  const x = start(t);
  assert.throws(() => exportHead(x.path, x.keys, null), { code: "observation_missing" });
  const first = x.record();
  const line = exportHead(x.path, x.keys, first);
  x.record();
  assert.ok(continues(line, x.path, x.keys));
  const raw = readFileSync(x.path, "utf8").split("\n");
  writeFileSync(x.path, `${raw[1]}\n`);
  assert.ok(!continues(line, x.path, x.keys), "the first one is gone");
  assert.ok(!continues("{}", x.path, x.keys));
});

test("a write that was cut short is put aside, and nothing that was confirmed is lost", (t) => {
  const w = new World();
  t.after(() => w.close());
  const path = join(w.dir, "register.jsonl");
  const register = new Register(path, null, w.clock);
  const first = register.note("principal", "one");
  const noted = register.note("principal", "two");
  const whole = readFileSync(path, "utf8");
  const read = (p: string): unknown => readRegister(p, noted);
  assert.equal(dropUnfinished(path, read), null, "a whole file is left alone");
  assert.throws(() => dropUnfinished(join(w.dir, "none"), read), { code: "register_required" });

  const entry = canonical({ contract: "gefi.cloudflare.register-entry.v1", seq: 3, previous: noted, at: w.now, item: { node: "principal", identity: "three" } });
  for (const length of [1, 40, entry.length]) {
    writeFileSync(path, whole + entry.slice(0, length));
    assert.throws(() => readRegister(path, noted), { code: "integrity_failed" });
    const aside = dropUnfinished(path, read);
    assert.equal(readFileSync(aside!, "utf8"), entry.slice(0, length), "nothing is thrown away");
    assert.equal(readFileSync(path, "utf8"), whole);
  }
  assert.equal(register.note("principal", "three"), digest(readRegister(path, noted).at(-1)), "it can be written again");
  // More than the last write is missing: a confirmed entry was cut. That is no crash, and the file stays as it is.
  const cut = whole.slice(0, -5);
  writeFileSync(path, cut);
  assert.throws(() => dropUnfinished(path, read), { code: "register_required" });
  assert.equal(readFileSync(path, "utf8"), cut);
  assert.ok(!existsSync(`${path}.trial`));
  assert.ok(dropUnfinished(path, (p) => readRegister(p, first)), "with an older head it is accepted, and the operator is told what to compare");
  // What the ledger withdrew and the register lost is named.
  const operator = new OperatorActions(w.ledger, new Register(path, first, w.clock));
  w.withdraw("principal", "demo-two-agent");
  assert.deepEqual(operator.unregistered(), [{ node: "principal", identity: "demo-two-agent" }]);
});

test("a full disk leaves the file as it was", (t) => {
  const w = new World();
  t.after(() => w.close());
  const path = join(w.dir, "lines");
  append(path, "one");
  assert.throws(() => append(path, "two", (file, bytes) => { appendFileSync(file, bytes.subarray(0, 2)); return 2; }), { code: "internal" });
  assert.throws(() => append(path, "two", (file, bytes) => { appendFileSync(file, bytes); throw new Error("no space"); }), /no space/);
  assert.equal(readFileSync(path, "utf8"), "one\n");
});

test("the archive that the Python tests read is read the same way here", (t) => {
  const fixture = join(import.meta.dirname, "../../../../tests/isolation/fixtures/audit-archive");
  if (!existsSync(fixture)) return t.skip("not_run: the model repository around this package is missing");
  const about = JSON.parse(readFileSync(join(fixture, "about.json"), "utf8")) as Record<string, string>;
  const checked = checkArchive(join(fixture, "archive"), new HostKeys({ [about["key_id"]!]: about["public_key_pem"]! }));
  assert.deepEqual([checked.problems, checked.digest, checked.archive!.integration], [[], about["noted"], "mock"]);
});
