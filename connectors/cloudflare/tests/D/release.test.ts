import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { readJournal } from "../../changes/state/migrations.ts";
import { composeRelease } from "../../release/compose.ts";
import type { ReleaseInput } from "../../release/compose.ts";
import { buildManifest, checkReadback, manifestDigest, readBundle, treeDigest, verifyManifest } from "../../release/manifest.ts";
import type { Built, File } from "../../release/manifest.ts";
import { copy, fixture, refuses } from "./helpers.ts";

const golden = fixture("manifest-golden.json");
const bytes = (value: string): Uint8Array => new TextEncoder().encode(value);
const files = (tree: Record<string, string>): File[] => Object.entries(tree).map(([path, value]) => ({ path, bytes: bytes(value) }));
const load = (entry: any): { built: Built[]; migrations: Record<string, File[]>; about: any } => ({
  built: entry.built.map((item: any) => ({ component: item.component, worker: item.worker, bundle: files(item.bundle), config: bytes(item.config) })),
  migrations: Object.fromEntries(Object.keys(entry.manifest.d1_migrations).map((name) => [name, files(golden.sql)])),
  about: { source_sha: entry.manifest.source_sha, run_id: "77", run_attempt: 2, environment: entry.environment },
});

test("manifests are byte for byte those of the pinned Python module", () => {
  for (const entry of golden.cases) {
    const { built, migrations, about } = load(entry);
    assert.deepEqual(buildManifest({ ...about, wrangler: "0.0.0-synthetic" }, built, migrations, golden.profile), entry.manifest);
    assert.equal(verifyManifest(entry.manifest, about, built, migrations, golden.profile), entry.manifest.manifest_digest);
  }
});

test("a changed manifest, byte, attempt, component or migration is refused", () => {
  const { built, migrations, about } = load(golden.cases[1]);
  const manifest = golden.cases[1].manifest;
  const check = (over: { manifest?: any; about?: any; built?: Built[]; migrations?: Record<string, File[]> }) => () =>
    verifyManifest(over.manifest ?? manifest, over.about ?? about, over.built ?? built, over.migrations ?? migrations, golden.profile);
  refuses("manifest_digest_mismatch", check({ manifest: { ...manifest, wrangler: "9" } }));
  refuses("manifest_identity_mismatch", check({ about: { ...about, run_attempt: 1 } }));
  refuses("manifest_identity_mismatch", check({ about: { ...about, environment: "staging" } }));
  refuses("manifest_digest_mismatch", check({ built: built.map((item, index) => (index === 0 ? { ...item, bundle: files({ "index.js": "other" }) } : item)) }));
  refuses("manifest_digest_mismatch", check({ built: built.map((item) => ({ ...item, config: bytes("{}") })) }));
  refuses("manifest_digest_mismatch", check({ migrations: { ...migrations, "demo-core/DB": files({ "0001_init.sql": "x" }) } }));
  refuses("databases_invalid", check({ migrations: {} }));
  const shorter = copy(manifest);
  shorter.components.pop();
  refuses("components_invalid", check({ manifest: { ...shorter, manifest_digest: manifestDigest(shorter) } }));
});

test("a bundle on disk holds regular files only", () => {
  const root = mkdtempSync(join(tmpdir(), "bundle-"));
  try {
    mkdirSync(join(root, "a"));
    writeFileSync(join(root, "a", "b.js"), "2");
    writeFileSync(join(root, "a.js"), "1");
    assert.equal(treeDigest(readBundle(root)), treeDigest(files({ "a.js": "1", "a/b.js": "2" })));
    symlinkSync("/etc/hostname", join(root, "link"));
    refuses("bundle_invalid", () => readBundle(root));
  } finally {
    rmSync(root, { recursive: true });
  }
});

test("readiness needs `ok` and the exact release", () => {
  const release = { source_sha: "a".repeat(40), manifest_digest: "b".repeat(64) };
  assert.equal(checkReadback({ ok: true, release }, release), "match");
  assert.equal(checkReadback({ ok: true, release: { ...release, manifest_digest: "c".repeat(64) } }, release), "version_mismatch");
  assert.equal(checkReadback({ ok: true }, release), "version_mismatch");
  assert.equal(checkReadback({ ok: "true", release }, release), "readback_not_ok");
  assert.equal(checkReadback("ok", release), "readback_missing");
});

function input(more: Partial<ReleaseInput> = {}, name = "demo-core"): ReleaseInput {
  const profile = { schema: "demo/v1", components: { staging: ["login", "core"] }, databases: { core: "core" } };
  const sql = files({ "0001_init.sql": "CREATE TABLE a (id INTEGER);" });
  const built: Built[] = [
    { component: "login", worker: "demo-login", bundle: files({ "index.js": "1" }), config: bytes('{"name":"demo-login"}') },
    { component: "core", worker: "demo-core", bundle: files({ "index.js": "2" }), config: bytes(`{"name":"${name}","d1_databases":[{"binding":"DB","database_name":"db-a"}],"services":[{"binding":"LOGIN","service":"demo-login"}]}`) },
  ];
  const expected = { source_sha: "a".repeat(40), run_id: "1", run_attempt: 1, environment: "staging" };
  const migrations = { "demo-core/DB": sql };
  return {
    manifest: buildManifest({ ...expected, wrangler: "0" }, built, migrations, profile), expected, built, migrations, profile, target: null,
    refs: { "demo-login": "ref-login", "demo-core": "ref-core" }, databases: { "db-a": { ref: "ref-db", journal: readJournal(sql) } }, traffic: [10, 100], ...more,
  };
}

test("a verified dry build becomes one ordered release", () => {
  const { manifest } = input();
  const [login, core] = composeRelease(input()) as [any, any];
  assert.deepEqual([login.ref, login.dependsOn, core.ref, core.dependsOn], ["ref-login", [], "ref-core", ["ref-login"]]);
  assert.equal(core.desired.bundleDigest, manifest.components[1]!.bundle_sha256);
  assert.deepEqual(core.desired.bindings.map((item: any) => item.target), ["db-a", "demo-login"]);
  assert.deepEqual(core.desired.databases, [{ ref: "ref-db", position: 1, journalDigest: manifest.d1_migrations["demo-core/DB"] }]);
});

test("a release that does not fit its own configuration is refused", () => {
  refuses("artifact_other_worker", () => composeRelease(input({}, "demo-other")));
  refuses("target_missing", () => composeRelease(input({ refs: {} })));
  refuses("migration_files_missing", () => composeRelease(input({ databases: {} })));
  refuses("manifest_digest_mismatch", () => composeRelease(input({ databases: { "db-a": { ref: "ref-db", journal: readJournal(files({ "0001_init.sql": "CREATE TABLE b (id INTEGER);" })) } } })));
});
