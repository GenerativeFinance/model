import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { ELIGIBLE, OPERATIONS } from "../../index.ts";
import { PROPOSALS, proposalSnapshot } from "../../registry/proposals.ts";
import { snapshot } from "../../registry/registry.ts";
import { INSPECT, LIST } from "../../registry/tuples.ts";
import { UNREGISTERED } from "../../registry/unregistered.ts";

const by = (id: string) => PROPOSALS.find((each) => each.id === id)!;
const v4 = (result: unknown) => ({ success: true, errors: [], messages: [], result });
/** Invented answers in the form of the published schema. No request was made to get them. */
const ANSWERS: Readonly<Record<string, readonly (readonly [string, unknown, object])[]>> = {
  "workers.subdomain.get": [
    ["private", { enabled: false, previews_enabled: false }, { workersDev: false, previews: false }],
    ["previews only", { enabled: false, previews_enabled: true }, { workersDev: false, previews: true }],
  ],
  "r2.domains.managed.get": [["public", { bucketId: "b".repeat(32), domain: "pub-example.r2.dev", enabled: true }, { publicAddress: true }]],
  "r2.domains.custom.list": [
    ["none", { domains: [] }, { customDomains: 0, enabledDomains: 0, enabledWithOldTls: 0 }],
    ["old and default TLS", {
      domains: [
        { domain: "a.example.com", enabled: true, status: { ownership: "active", ssl: "active" }, minTLS: "1.2" },
        { domain: "b.example.com", enabled: true, status: { ownership: "active", ssl: "active" } },
        { domain: "c.example.com", enabled: false, status: { ownership: "deactivated", ssl: "pending" }, minTLS: "1.0" },
      ],
    }, { customDomains: 3, enabledDomains: 2, enabledWithOldTls: 1 }],
  ],
  "r2.cors.get": [
    ["one site", { rules: [{ allowed: { methods: ["GET"], origins: ["https://example.com"] } }] }, { rules: 1, anyOrigin: false, writesFromAnyOrigin: false }],
    ["every site may write", {
      rules: [{ allowed: { methods: ["GET"], origins: ["*"] } }, { id: "x", allowed: { methods: ["PUT"], origins: ["https://example.com", "*"] }, maxAgeSeconds: 60 }],
    }, { rules: 2, anyOrigin: true, writesFromAnyOrigin: true }],
  ],
};

test("a proposal is nowhere registered, enabled or reachable", () => {
  const used = new Set([...Object.values(LIST), ...Object.values(INSPECT).flatMap((views) => Object.values(views ?? {}))].flatMap((tuple) => tuple.operations));
  const paths = new Set([...OPERATIONS.values()].map((each) => `${each.method} ${each.path}`));
  assert.equal(PROPOSALS.length, 4);
  for (const { id, path, schema, open, permission } of PROPOSALS) {
    assert.ok(!OPERATIONS.has(id) && !ELIGIBLE.includes(id) && !used.has(id) && !paths.has(`GET ${path}`), id);
    assert.ok(UNREGISTERED.some((each) => each.request === `GET ${path}`), id);
    assert.equal(schema.method, "GET");
    assert.ok(open.length > 0, `${id} has nothing to settle, so it should be reviewed and not proposed`);
    // Only a permission that the schema publishes may be named.
    assert.ok(permission === null ? schema.permissions.length === 0 : schema.permissions.includes(permission), id);
  }
  assert.equal(proposalSnapshot.source.commit, snapshot.source.commit);
});

test("no code that runs a call can see the proposals", () => {
  const root = new URL("../../", import.meta.url);
  const files = ["transport", "transport/providers", "contracts/v1", "mcp", "policy"].flatMap((folder) =>
    readdirSync(new URL(`${folder}/`, root)).filter((name) => name.endsWith(".ts")).map((name) => `${folder}/${name}`));
  assert.ok(files.length > 20);
  for (const file of [...files, "index.ts", "registry/tuples.ts", "registry/registry.ts"]) assert.ok(!readFileSync(new URL(file, root), "utf8").includes("proposals"), file);
});

test("an answer becomes facts without an address or an identifier", async (t) => {
  assert.deepEqual(Object.keys(ANSWERS).sort(), PROPOSALS.map((each) => each.id).sort());
  for (const [id, answers] of Object.entries(ANSWERS)) {
    for (const [name, result, facts] of answers) {
      await t.test(`${id}: ${name}`, () => {
        const found = by(id).facts(v4(result));
        assert.deepEqual(found, facts);
        assert.doesNotMatch(JSON.stringify(found), /example|r2\.dev|b{32}/);
      });
    }
  }
});

test("an answer of another form is refused and never read as private", () => {
  for (const { id, facts } of PROPOSALS) {
    for (const bad of [null, {}, v4(null), v4({}), v4([]), { success: false, errors: [], messages: [], result: ANSWERS[id]![0]![1] }, { result: ANSWERS[id]![0]![1] }]) {
      assert.throws(() => facts(bad), { reason: "provider_schema_changed" }, `${id} ${JSON.stringify(bad)}`);
    }
  }
  assert.throws(() => by("workers.subdomain.get").facts(v4({ enabled: "false", previews_enabled: false })), { reason: "provider_schema_changed" });
  assert.throws(() => by("r2.domains.custom.list").facts(v4({ domains: [{ enabled: true, minTLS: "2.0" }] })), { reason: "provider_schema_changed" });
  assert.throws(() => by("r2.cors.get").facts(v4({ rules: [{ allowed: { methods: ["PATCH"], origins: ["*"] } }] })), { reason: "provider_schema_changed" });
});
