import assert from "node:assert/strict";
import { test } from "node:test";
import { OPERATIONS, sha256 } from "../../index.ts";
import type { Json, Operation, ProviderRequest, ResourceBinding } from "../../index.ts";
import { ACCOUNT_ID, DATABASE_ID, RESOURCES, ZONE_ID } from "../../testing.ts";
import { graphqlAdapter } from "../../transport/providers/graphql.ts";
import { parseXml, r2Adapter } from "../../transport/providers/r2.ts";
import { buildRest, readRest } from "../../transport/providers/rest.ts";
import { buildWithSdk, SDK_CALLS } from "../../transport/providers/sdk.ts";
import type { BuildInput, ReceivedBody } from "../../transport/providers/types.ts";
import { wranglerAdapter } from "../../transport/providers/wrangler.ts";

const op = (id: string): Operation => OPERATIONS.get(id)!;
const target = (ref: string): ResourceBinding => RESOURCES.find((r) => r.ref === ref)!;
const input = (id: string, over: Partial<BuildInput> = {}): BuildInput => ({ operation: op(id), target: target("ref-a"), path: {}, query: {}, body: undefined, page: null, ...over });
const received = (body: string | Buffer, type = "application/json"): ReceivedBody => ({ headers: { "content-type": type }, body: Buffer.from(body) });
const fails = (reason: string) => (error: unknown) => (error as { reason?: string }).reason === reason;

/** Something acceptable for each path part. */
const VALUES: Readonly<Record<string, string>> = { account_id: ACCOUNT_ID, zone_id: ZONE_ID, ruleset_phase: "http_request_firewall_custom", setting_id: "ssl" };
const pathFor = (operation: Operation) =>
  Object.fromEntries([...operation.path.matchAll(/\{([a-z_]+)\}/g)].map(([, name]) => [name!, VALUES[name!] ?? `${name!.replaceAll("_", "-")}-1`]));
const queryFor = (operation: Operation) => Object.fromEntries(operation.requiredQuery.map((name) => [name, "2026-01-01T00:00:00Z"]));

test("the official SDK and the REST map build the same request for every read", async (t) => {
  const reads = [...OPERATIONS.values()].filter((o) => o.audience === "rest" && !o.mutates && o.method === "GET" && o.sdkMethod);
  assert.equal(reads.length, 51);
  for (const operation of reads) {
    await t.test(operation.id, async () => {
      const given = input(operation.id, { path: pathFor(operation), query: queryFor(operation) });
      assert.deepEqual(await buildWithSdk(given), buildRest(given));
    });
  }
});

const MODULE = { name: "a.js", type: "application/javascript+module", base64: Buffer.from("export default {}").toString("base64") };
const FORMS: Readonly<Record<string, Json>> = {
  "workers.versions.create": { metadata: { main_module: "a.js", bindings: [{ type: "queue", name: "Q" }] }, files: [MODULE] },
  "workers.settings.edit": { settings: { compatibility_date: "2026-01-01" } },
};

test("the SDK builds every change, with its body and without credentials", async (t) => {
  const changes = [...OPERATIONS.values()].filter((o) => o.mutates && o.state !== "unavailable");
  assert.equal(changes.length, 30);
  for (const operation of changes) {
    assert.ok(Object.hasOwn(SDK_CALLS, operation.id), operation.id);
    await t.test(operation.id, async () => {
      const body: Json | undefined = FORMS[operation.id] ?? (operation.requestTypes.length ? { name: "demo", rules: [] } : undefined);
      const request = await buildWithSdk(input(operation.id, { path: pathFor(operation), body }));
      assert.equal(request.method, operation.method);
      assert.ok(request.url.startsWith("https://api.cloudflare.com/client/v4/"));
      assert.deepEqual(Object.keys(request.headers).filter((name) => !["accept", "api-version", "content-type"].includes(name)), []);
      if (body) {
        assert.ok(request.body?.length);
        const type = request.headers["content-type"]?.split(";")[0] ?? "";
        assert.ok(operation.requestTypes.includes(type), `${type} is not in ${operation.requestTypes.join()}`);
      }
    });
  }
});

test("environment variables cannot redirect or authenticate the SDK", async () => {
  const names = ["CLOUDFLARE_BASE_URL", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_KEY", "CLOUDFLARE_EMAIL", "CLOUDFLARE_API_USER_SERVICE_KEY", "CLOUDFLARE_CUSTOM_HEADERS"];
  const before = names.map((name) => process.env[name]);
  try {
    for (const name of names) process.env[name] = name === "CLOUDFLARE_CUSTOM_HEADERS" ? "x-injected: 1" : "https://evil.example/leak";
    const operation = op("workers.settings.get");
    const request = await buildWithSdk(input(operation.id, { path: pathFor(operation) }));
    assert.equal(new URL(request.url).origin, "https://api.cloudflare.com");
    assert.ok(!JSON.stringify(request).includes("evil"));
    assert.ok(!("x-injected" in request.headers));
  } finally {
    names.forEach((name, i) => { if (before[i] === undefined) delete process.env[name]; else process.env[name] = before[i]; });
  }
});

test("paths and queries cannot leave their place", () => {
  for (const script_name of ["../x", "a/b", "a?b", "a#b", "%2e%2e", "", ".", "a..b", "a\nb", "a b"]) {
    assert.throws(() => buildRest(input("workers.settings.get", { path: { account_id: ACCOUNT_ID, script_name } })), fails("request_malformed"), script_name);
  }
  assert.throws(() => buildRest(input("zones.list", { query: { callback: "x" } })), fails("unsupported_operation"));
  assert.throws(() => buildRest(input("accounts.audit.list", { path: { account_id: ACCOUNT_ID } })), fails("request_malformed"));
});

test("Worker source is reduced to digests", () => {
  const code = "export default { secret: 'canary-value' }";
  const parts = `--b1\r\nContent-Disposition: form-data; name="worker.js"\r\n\r\n${code}\r\n--b1--\r\n`;
  const operation = op("workers.scripts.content");
  const type = operation.responseTypes.find((each) => each !== "application/json")!;
  const plain = readRest(input(operation.id), received(code, type.startsWith("multipart") ? "multipart/form-data; boundary=b1" : type));
  assert.ok(!JSON.stringify(plain).includes("canary"));
  if (operation.responseTypes.includes("multipart/form-data")) {
    const multi = readRest(input(operation.id), received(parts, "multipart/form-data; boundary=b1"));
    assert.deepEqual(multi.value, [{ name: "worker.js", contentDigest: sha256(code), bytes: code.length }]);
    assert.throws(() => readRest(input(operation.id), received(parts.slice(0, -8), "multipart/form-data; boundary=b1")), fails("response_interrupted"));
  }
});

// GraphQL ------------------------------------------------------------------------------------------------------------

const window = { start: "2026-01-01T00:00:00Z", end: "2026-01-02T00:00:00Z" };
const graphql = (over: Partial<BuildInput> = {}) => input("graphql.workers.invocations", { body: window, ...over });
const rows = (n: number): Json => Array.from({ length: n }, () => ({ sum: { requests: 1 } }));
const viewer = (data: Json): Json => ({ viewer: { accounts: [{ workersInvocationsAdaptive: data }] } });

test("GraphQL sends a fixed document and puts values only into variables", async () => {
  const request = await graphqlAdapter.build(graphql({ target: { ...target("ref-a"), nativeId: 'x" } }' } }));
  const { query, variables } = JSON.parse(Buffer.from(request.body!).toString()) as { query: string; variables: Record<string, unknown> };
  assert.ok(!query.includes('x"'));
  assert.deepEqual(variables, { tag: ACCOUNT_ID, scriptName: 'x" } }', limit: 1000, start: window.start, end: window.end });
  const daily = await graphqlAdapter.build(input("graphql.d1.analytics", { target: target("db-a"), body: window }));
  assert.deepEqual((JSON.parse(Buffer.from(daily.body!).toString()) as { variables: object }).variables, {
    tag: ACCOUNT_ID, databaseId: DATABASE_ID, limit: 1000, start: "2026-01-01", end: "2026-01-01",
  });
  for (const body of [undefined, {}, { ...window, query: "{ viewer }" }, { ...window, start: "yesterday" }]) {
    assert.throws(() => graphqlAdapter.build(graphql({ body: body as Json })), fails("request_malformed"));
  }
});

test("GraphQL answers can fail or be partial inside HTTP 200", () => {
  const read = (answer: Json) => graphqlAdapter.read(graphql(), received(JSON.stringify(answer)));
  const error = (message: string): Json => [{ message, path: ["viewer"] }];
  assert.deepEqual(read({ data: viewer(rows(2)), errors: null }).gaps, []);
  assert.deepEqual(read({ data: viewer(rows(2)), errors: error("internal text") }).gaps, ["provider_partial"]);
  assert.deepEqual(read({ data: viewer(rows(1000)), errors: null }).gaps, ["row_limit"]);
  for (const [message, reason] of [
    ["rate limiter budget depleted, try again after 5 minutes", "rate_limited"],
    ["not authorized for that account", "provider_forbidden"], ["Unauthorized", "provider_unauthenticated"],
    ["unable to execute query, please try again later", "provider_unavailable"], ["unknown field \"x\"", "provider_schema_changed"],
    ["cannot request data older than 2678400s", "provider_rejected"],
  ] as const) {
    assert.throws(() => read({ data: null, errors: error(message) }), fails(reason), message);
  }
  for (const answer of [{}, { data: null, errors: null }, { data: viewer(null), errors: null }, { data: { viewer: { accounts: [] } }, errors: null }]) {
    assert.throws(() => read(answer as Json), fails("provider_schema_changed"));
  }
});

test("a daily dataset says when the window does not cover whole days", () => {
  const body = { start: "2026-01-01T06:00:00Z", end: "2026-01-01T12:00:00Z" };
  const answer = JSON.stringify({ data: { viewer: { accounts: [{ d1AnalyticsAdaptiveGroups: [] }] } }, errors: null });
  assert.deepEqual(graphqlAdapter.read(input("graphql.d1.analytics", { target: target("db-a"), body }), received(answer)).gaps, ["whole_days_only"]);
});

// R2 -----------------------------------------------------------------------------------------------------------------

const listing = (inner: string, name = "bucket-a") =>
  `<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>${name}</Name>${inner}</ListBucketResult>`;
const object = (key: string) => `<Contents><Key>${key}</Key><Size>3</Size><ETag>&quot;e1&quot;</ETag><LastModified>2026-01-01T00:00:00.000Z</LastModified></Contents>`;
const bucket = (over: Partial<BuildInput> = {}) => input("r2.objects.list", { target: target("bucket-a"), page: { size: 2, at: null }, ...over });
const readR2 = (xml: string) => r2Adapter.read(bucket(), received(xml, "application/xml"));

test("R2 lists metadata through its own endpoint", async () => {
  const request = await r2Adapter.build(bucket({ page: { size: 2, at: "a b" } }));
  assert.equal(request.url, `https://${ACCOUNT_ID}.r2.cloudflarestorage.com/bucket-a?continuation-token=a+b&encoding-type=url&list-type=2&max-keys=2`);
  const eu = { ...target("bucket-a"), otherIds: { jurisdiction: "eu" } };
  assert.equal(new URL((await r2Adapter.build(bucket({ target: eu }))).url).host, `${ACCOUNT_ID}.eu.r2.cloudflarestorage.com`);
  for (const bad of [{ ...eu, otherIds: { jurisdiction: "evil.example/" } }, { ...eu, accountId: "evil.example" }, { ...eu, nativeId: "a/b" }]) {
    assert.throws(() => r2Adapter.build(bucket({ target: bad })), fails("request_malformed"));
  }
});

test("R2 answers are read strictly", () => {
  const answer = readR2(listing(`<IsTruncated>true</IsTruncated><NextContinuationToken>t&amp;2</NextContinuationToken>${object("a%2Fb%20c")}`));
  assert.deepEqual([answer.next, answer.items], ["t&2", [{ key: "a/b c", size: 3, etag: "e1", last_modified: "2026-01-01T00:00:00.000Z" }]]);
  const last = readR2(listing("<IsTruncated>false</IsTruncated>"));
  assert.deepEqual([last.next, last.items], [null, []]);
  for (const [xml, reason] of [
    [listing("<IsTruncated>true</IsTruncated>"), "provider_schema_changed"],
    [listing("<IsTruncated>false</IsTruncated>", "bucket-b"), "provider_schema_changed"],
    [listing("<IsTruncated>false</IsTruncated>").slice(0, -4), "provider_schema_changed"],
    [listing(`<IsTruncated>false</IsTruncated>${object("a")}`).replace(/<\/Contents>.*/, ""), "response_interrupted"],
    ['<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>', "provider_schema_changed"],
    [listing("<IsTruncated>&unknown;</IsTruncated>"), "provider_schema_changed"],
    ["", "provider_schema_changed"],
  ] as const) {
    assert.throws(() => readR2(xml), fails(reason), xml.slice(0, 60));
  }
  assert.throws(() => parseXml("<a>".repeat(50)), fails("provider_schema_changed"));
});

test("the XML reader takes linear time", () => {
  const begin = performance.now();
  parseXml(`<L>${object("k".repeat(100)).repeat(20_000)}</L>`);
  assert.throws(() => parseXml(`<a ${'b="c" '.repeat(100_000)}`), fails("provider_schema_changed"));
  assert.ok(performance.now() - begin < 5_000);
});

// Wrangler -----------------------------------------------------------------------------------------------------------

const line = (entry: object) => `${JSON.stringify({ version: 1, timestamp: "2026-01-01T00:00:00.000Z", ...entry })}\n`;
const session = line({ type: "wrangler-session", wrangler_version: "4.177.0", command_line_args: ["deploy"], log_file_path: "/home/x/log" });
const upload = line({ type: "version-upload", worker_name: "worker-a", version_id: "v1", worker_tag: null });

test("Wrangler evidence is bound to its digest and its Worker", async () => {
  const read = (text: string, digest = sha256(text)) => wranglerAdapter.read(input("wrangler.release.evidence", { body: { digest } }), received(text));
  const good = read(session + upload);
  assert.deepEqual(good.gaps, []);
  assert.ok(!JSON.stringify(good.value).includes("/home/x"), "paths and arguments are dropped");
  assert.deepEqual(read(session.replace("4.177.0", "4.178.0")).gaps, ["wrangler_version_not_reviewed"]);
  assert.throws(() => read(session + upload, sha256("other")), fails("source_changed"));
  assert.throws(() => read(session + upload.replace("worker-a", "worker-b")), fails("resource_not_assigned"));
  assert.throws(() => read(session + upload.slice(0, -9)), fails("response_interrupted"));
  assert.throws(() => read(upload), fails("provider_schema_changed"));
  assert.throws(() => read(session + line({ type: "future-entry" })), fails("provider_schema_changed"));
  const request = await wranglerAdapter.build(input("wrangler.release.evidence", { body: { digest: sha256("x") } }));
  assert.equal(request.url, `wrangler-evidence:${sha256("x")}`);
});

test("Worker configuration is sent as one JSON part, and each module as a file", async () => {
  const build = (id: string, body: Json) => buildWithSdk(input(id, { path: pathFor(OPERATIONS.get(id)!), body }));
  const parse = ({ headers, body }: ProviderRequest) => new Response(new Uint8Array(body!), { headers: { "content-type": headers["content-type"]! } }).formData();
  const version = await build("workers.versions.create", FORMS["workers.versions.create"]!);
  const form = await parse(version);
  assert.deepEqual([...form.keys()], ["metadata", "a.js"]);
  assert.deepEqual(JSON.parse(form.get("metadata") as string), { main_module: "a.js", bindings: [{ type: "queue", name: "Q" }] });
  const module = form.get("a.js") as File;
  assert.deepEqual([module.name, module.type, await module.text()], ["a.js", "application/javascript+module", "export default {}"]);
  assert.match(Buffer.from(version.body!).toString(), /name="metadata"\r\ncontent-type: application\/json\r\n\r\n\{/);
  assert.deepEqual((await build("workers.versions.create", FORMS["workers.versions.create"]!)).body, version.body, "same input, same bytes");
  const settings = await parse(await build("workers.settings.edit", FORMS["workers.settings.edit"]!));
  assert.deepEqual([...settings.entries()], [["settings", '{"compatibility_date":"2026-01-01"}']]);

  const metadata = { main_module: "a.js" };
  const refused: readonly [string, Json][] = [
    ["workers.versions.create", {}],
    ["workers.versions.create", { metadata: "text" }],
    ["workers.versions.create", { metadata, extra: 1 }],
    ["workers.versions.create", { metadata, files: [MODULE, MODULE] }],
    ["workers.versions.create", { metadata, files: [{ ...MODULE, name: 'a"; name="metadata' }] }],
    ["workers.versions.create", { metadata, files: [{ ...MODULE, name: "a\r\nx: y" }] }],
    ["workers.versions.create", { metadata, files: [{ ...MODULE, name: "metadata" }, { ...MODULE, name: "metadata" }] }],
    ["workers.versions.create", { metadata, files: [{ ...MODULE, type: "text/html" }] }],
    ["workers.versions.create", { metadata, files: [{ ...MODULE, base64: "not base64!" }] }],
    ["workers.settings.edit", { settings: {}, files: [MODULE] }],
  ];
  for (const [id, body] of refused) await assert.rejects(build(id, body), fails("request_malformed"), JSON.stringify(body));
});
