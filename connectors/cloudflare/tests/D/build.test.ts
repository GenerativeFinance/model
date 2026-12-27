// A synthetic build on disk, whose manifest was written by GeFi's own module at the pinned commit. integration: mock
import assert from "node:assert/strict";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { sha256 } from "../../plans/core.ts";
import { readBuild, rehearseBuild } from "../../release/certification/build.ts";
import type { BuildPlace } from "../../release/certification/build.ts";
import type { Built } from "../../release/manifest.ts";
import { buildManifest, manifestDigest } from "../../release/manifest.ts";
import { refuses } from "./helpers.ts";

const FIXTURE = fileURLToPath(new URL("fixtures/stored", import.meta.url));
const at = (folder: string, more: Partial<BuildPlace["expected"]> = {}): BuildPlace => ({
  root: join(folder, "artifact"), workers: join(folder, "workers"), target: null,
  profile: { schema: "gefi.cloudflare-release-manifest/v1", components: { staging: ["auth", "compliance", "api"] }, databases: { compliance: "compliance", api: "api" } },
  expected: { source_sha: "c".repeat(40), run_id: "77", run_attempt: 2, environment: "staging", ...more },
});
function changed(act: (folder: string) => void): BuildPlace {
  const folder = mkdtempSync(join(tmpdir(), "build-"));
  copies.push(folder);
  cpSync(FIXTURE, folder, { recursive: true });
  act(folder);
  return at(folder);
}
const copies: string[] = [];
test.after(() => copies.forEach((folder) => rmSync(folder, { recursive: true })));

test("a stored build is released, interrupted at every receipt and taken back, all in memory", () => {
  const result = rehearseBuild(at(FIXTURE));
  assert.deepEqual(result.blockers, []);
  const all = (share: string) => ({ "demo-auth-staging": share, "demo-compliance-staging": share, "demo-api-staging": share });
  assert.equal(result.release["end"], "verified:read_back");
  assert.deepEqual(result.release["serving"], all("new:100"));
  // One upload and three shares for each of three Workers.
  assert.equal(result.release["commands"], 12);
  // For each command there is one moment in which nobody can tell whether it was sent.
  const run = 2 * Number(result.release["receipts"]);
  assert.deepEqual(result.interruptions, { run, completed: run - 12, stopped: 12, repeatedEffects: 0 });
  assert.deepEqual(result.rollback, { end: "verified:read_back", serving: all("old:100"), dataRestored: false });
  assert.deepEqual([result.integration, result.qualifies, result.notRun.includes("wrangler build or dry run")], ["simulated", false, true]);
  assert.equal(rehearseBuild(at(FIXTURE)).digest, result.digest);
});

test("a build that is not exactly the recorded one is refused before anything is planned", () => {
  const stage = "artifact/staging";
  const edit = (path: string, change: (text: string) => string) => (folder: string): void => writeFileSync(join(folder, path), change(readFileSync(join(folder, path), "utf8")));
  const manifest = (change: (value: any) => void) => edit(`${stage}/release-manifest.json`, (text) => {
    const value = JSON.parse(text);
    change(value);
    return JSON.stringify({ ...value, manifest_digest: manifestDigest(value) });
  });
  const cases: readonly (readonly [string, (folder: string) => void])[] = [
    ["manifest_digest_mismatch", edit(`${stage}/bundles/api/lib/a.js`, (text) => `${text} `)],
    ["manifest_digest_mismatch", (folder) => writeFileSync(join(folder, stage, "bundles/auth/extra.js"), "1")],
    ["manifest_digest_mismatch", edit(`${stage}/configs/api/wrangler.jsonc`, (text) => `${text}\n`)],
    ["manifest_digest_mismatch", edit("workers/api/migrations/0002_author.sql", (text) => `${text}DROP TABLE notes;\n`)],
    ["manifest_digest_mismatch", (folder) => writeFileSync(join(folder, "workers/api/migrations/0003_more.sql"), "SELECT 1;")],
    ["manifest_digest_mismatch", edit(`${stage}/release-manifest.json`, (text) => text.replace("0.0.0-synthetic", "9.9.9"))],
    ["bundle_missing", (folder) => rmSync(join(folder, stage, "bundles/auth"), { recursive: true })],
    ["artifact_missing", (folder) => rmSync(join(folder, stage, "configs/auth/wrangler.jsonc"))],
    ["artifact_missing", (folder) => rmSync(join(folder, stage, "release-manifest.json"))],
    ["migrations_missing", (folder) => rmSync(join(folder, "workers/api/migrations"), { recursive: true })],
    ["bundle_invalid", (folder) => symlinkSync("/etc/hostname", join(folder, stage, "bundles/auth/link.js"))],
    ["manifest_invalid", edit(`${stage}/release-manifest.json`, () => "[")],
    ["manifest_invalid", edit(`${stage}/release-manifest.json`, () => "null")],
    ["components_invalid", manifest((value) => value.components.reverse())],
    ["components_invalid", manifest((value) => value.components.pop())],
    ["databases_invalid", manifest((value) => delete value.d1_migrations["demo-api-staging/DB"])],
  ];
  for (const [code, act] of cases) refuses(code, () => readBuild(changed(act)));
  // Another run, attempt or commit is another build, even with the same bytes.
  for (const more of [{ run_id: "78" }, { run_attempt: 1 }, { source_sha: "d".repeat(40) }]) refuses("manifest_identity_mismatch", () => readBuild(at(FIXTURE, more)));
  refuses("environment_invalid", () => readBuild(at(FIXTURE, { environment: "prod" })));
  refuses("components_invalid", () => readBuild({ ...at(FIXTURE), profile: { ...at(FIXTURE).profile, components: { staging: ["../auth"] } } }));
});

test("regional siblings come from one file with a target of their own", () => {
  const config = JSON.stringify({
    name: "demo-api", main: "index.js", compatibility_date: "2025-12-01",
    env: Object.fromEntries(["eu", "us", "prod"].map((region) => [region, {
      d1_databases: [{ binding: "DB", database_name: `demo-${region}`, database_id: "synthetic" }],
      ...(region === "prod" ? { services: [{ binding: "EU", service: "demo-api-eu" }, { binding: "US", service: "demo-api-us" }] } : {}),
    }])),
  });
  const target = { "api-eu": "eu", "api-us": "us", api: "prod" };
  const place = (folder: string): BuildPlace => ({
    ...at(folder, { environment: "prod" }), target,
    profile: { schema: "gefi.cloudflare-release-manifest/v1", components: { prod: Object.keys(target) }, databases: { "api-eu": "api", "api-us": "api", api: "api" } },
  });
  const { root, workers } = changed((folder) => {
    const built = Object.entries(target).map(([component, region]): Built => {
      const base = join(folder, "artifact/prod");
      mkdirSync(join(base, "bundles", component), { recursive: true });
      mkdirSync(join(base, "configs", component), { recursive: true });
      writeFileSync(join(base, "bundles", component, "index.js"), component);
      writeFileSync(join(base, "configs", component, "wrangler.jsonc"), config);
      return { component, worker: `demo-api-${region}`, bundle: [{ path: "index.js", bytes: Buffer.from(component) }], config: Buffer.from(config) };
    });
    const sql = ["0001_init.sql", "0002_author.sql"].map((path) => ({ path, bytes: readFileSync(join(folder, "workers/api/migrations", path)) }));
    const manifest = buildManifest({ source_sha: "c".repeat(40), run_id: "77", run_attempt: 2, environment: "prod", wrangler: "0.0.0-synthetic" }, built, Object.fromEntries(built.map((item) => [`${item.worker}/DB`, sql])), place(folder).profile);
    writeFileSync(join(folder, "artifact/prod/release-manifest.json"), JSON.stringify(manifest));
  });
  const folder = join(root, "..");
  assert.equal(workers, join(folder, "workers"));
  const result = rehearseBuild(place(folder), [25, 100]);
  assert.deepEqual([result.blockers, result.release["end"], result.interruptions.stopped, result.interruptions.repeatedEffects], [[], "verified:read_back", 9, 0]);
  assert.equal(result.interruptions.completed + result.interruptions.stopped, result.interruptions.run);
  assert.deepEqual(result.release["serving"], { "demo-api-eu": "new:100", "demo-api-us": "new:100", "demo-api-prod": "new:100" });
  refuses("environment_missing", () => rehearseBuild({ ...place(folder), target: { api: "prod" } }));
  refuses("artifact_other_worker", () => rehearseBuild({ ...place(folder), target: { ...target, "api-eu": "us" } }));
});

test("two Workers cannot bring different files for one database", () => {
  const place = changed((folder) => {
    const base = join(folder, "artifact/staging");
    const path = join(base, "configs/compliance/wrangler.jsonc");
    writeFileSync(path, readFileSync(path, "utf8").replace('"demo-compliance", "database_id"', '"demo-api", "database_id"'));
    const manifest = JSON.parse(readFileSync(join(base, "release-manifest.json"), "utf8"));
    manifest.components[1].config_sha256 = sha256(readFileSync(path));
    writeFileSync(join(base, "release-manifest.json"), JSON.stringify({ ...manifest, manifest_digest: manifestDigest(manifest) }));
  });
  refuses("databases_invalid", () => rehearseBuild(place));
});

test("the rehearsal has no way to start a process or to reach a network", () => {
  const source = readFileSync(new URL("../../release/certification/build.ts", import.meta.url), "utf8");
  assert.doesNotMatch(source, /child_process|node:(?:http|https|net|tls|dns)|fetch\(/);
});
