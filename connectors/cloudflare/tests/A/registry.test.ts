import assert from "node:assert/strict";
import { test } from "node:test";
import { digest, findDrift, OPERATIONS, quarantined, REGISTRY_DIGEST, tupleOf, TOOL_NAMES } from "../../index.ts";
import type { ToolCall } from "../../index.ts";
import { KINDS, VIEWS } from "../../contracts/v1/tools.ts";
import { REST_ROWS } from "../../registry/operations/reviewed.ts";
import { registryIdentity, snapshot } from "../../registry/registry.ts";
import type { OperationSnapshot, Snapshot } from "../../registry/spec.ts";
import { SpecReader } from "../../registry/spec.ts";
import { APPLY_OPERATIONS, INSPECT, LIST, STATE_READS } from "../../registry/tuples.ts";
import { common } from "../../testing.ts";

test("all 85 reviewed operations are present, and none can change without a review", () => {
  assert.equal(REST_ROWS.length, 85);
  assert.equal(snapshot.operations.length, 85);
  assert.equal(OPERATIONS.size, 91);
  // D1 reads and writes share one endpoint, which is why reads may use reviewed templates only.
  assert.equal(new Set(REST_ROWS.map(([, , , method, path]) => `${method} ${path}`)).size, 84);
  const states = Object.groupBy([...OPERATIONS.values()], (o) => o.state);
  assert.deepEqual([states.supported?.length, states.gated?.length, states.unavailable?.length], [48, 37, 6]);
  // The digest names this exact register. Change it here in the same review that changes the register.
  assert.equal(REGISTRY_DIGEST, "b34404345dee26f346c536d320ae28d8007a43070df6c29ff8200b4d89adb516");
});

test("every change is off by default, and every operation that is off says why", () => {
  for (const operation of OPERATIONS.values()) {
    if (operation.mutates) assert.notEqual(operation.state, "supported", operation.id);
    assert.equal(operation.state === "supported", operation.stateReason === null, operation.id);
    if (operation.state !== "unavailable") assert.ok(operation.permission, operation.id);
  }
});

test("the tuple table names only known operations of the right kind", () => {
  const tuples = [...Object.values(LIST), ...Object.values(INSPECT).flatMap((views) => Object.values(views))];
  for (const { privilege, operations } of tuples) {
    for (const id of operations) {
      const operation = OPERATIONS.get(id);
      assert.ok(operation, id);
      assert.equal(operation.mutates, false);
      if (operation.privilege === "S") assert.equal(privilege, "S", id);
    }
  }
  assert.ok(STATE_READS.every((id) => OPERATIONS.get(id)?.privilege === "R" && OPERATIONS.get(id)?.state === "supported"));
  assert.ok(APPLY_OPERATIONS.every((id) => OPERATIONS.get(id)?.mutates));
  assert.ok(!APPLY_OPERATIONS.some((id) => id.startsWith("workers.versions") || id.startsWith("workers.deployments")));
});

test("every kind and view is either mapped or refused", () => {
  let mapped = 0;
  for (const kind of KINDS) {
    for (const view of VIEWS) if (tupleOf({ tool: "cf_inspect", input: { ...common(), ref: "ref-a", view } } as ToolCall, [kind])) mapped += 1;
  }
  assert.equal(mapped, 39);
  assert.equal(TOOL_NAMES.length, 18);
});

const change = (over: Partial<OperationSnapshot>): Snapshot => ({
  ...snapshot, operations: snapshot.operations.map((o) => (o.id === "workers.scripts.list" ? { ...o, ...over } : o)),
});

test("each kind of schema drift is found, and what breaks is blocked", async (t) => {
  const permissions = snapshot.operations.find((o) => o.id === "workers.scripts.list")!.permissions;
  const cases: readonly [string, Partial<OperationSnapshot>, string, boolean][] = [
    ["method changed", { method: "POST" }, "route_changed", true],
    ["path changed", { path: "/accounts/{account_id}/workers/new" }, "route_changed", true],
    ["role removed", { permissions: [] }, "permission_removed", true],
    ["role added", { permissions: [...permissions, "Extra Read"] }, "permission_added", false],
    ["required argument", { query: [{ name: "region", required: true, min: null, max: null, schemaDigest: "0".repeat(64) }] }, "required_argument_added", true],
    ["JSON swapped for multipart", { responseTypes: ["multipart/form-data"] }, "content_type_changed", true],
    ["deprecated", { deprecated: true }, "deprecated", true],
    ["response shape", { responseDigest: "0".repeat(64) }, "response_changed", true],
    ["paging", { resultInfo: ["cursor", "x"] }, "paging_changed", true],
  ];
  for (const [name, over, kind, blocks] of cases) {
    await t.test(name, () => {
      const drift = findDrift(snapshot, change(over));
      assert.ok(drift.some((each) => each.kind === kind), JSON.stringify(drift));
      assert.equal(quarantined(drift).has("workers.scripts.list"), blocks);
    });
  }
  await t.test("required header removed", () => {
    const changed = findDrift(change({ requiredHeaders: ["api-version"] }), change({ requiredHeaders: [] }));
    assert.deepEqual(changed, [{ id: "workers.scripts.list", kind: "argument_removed", detail: "header api-version", blocks: true }]);
  });
  await t.test("method retired", () => {
    const after = { ...snapshot, operations: snapshot.operations.slice(1) };
    assert.deepEqual([...quarantined(findDrift(snapshot, after))], [snapshot.operations[0]!.id]);
  });
  assert.deepEqual(findDrift(snapshot, snapshot), []);
});

test("the schema reader follows references and ignores wording", () => {
  const document = (over: { description?: string; type?: string } = {}) => ({
    info: { version: "1" },
    components: { schemas: { Item: { type: "object", description: over.description ?? "a", properties: { title: { type: over.type ?? "string" } } } } },
    paths: {
      "/accounts/{id}": {
        parameters: [{ in: "path", name: "id" }],
        get: { "x-api-token-group": ["B", "A"], responses: { 200: { content: { "application/json": { schema: { $ref: "#/components/schemas/Item" } } } } } },
      },
    },
  });
  const read = (over = {}) => new SpecReader(document(over)).operation("x", "GET", "/accounts/{account_id}")!;
  assert.deepEqual(read().permissions, ["A", "B"]);
  assert.equal(read().responseDigest, read({ description: "b" }).responseDigest);
  assert.notEqual(read().responseDigest, read({ type: "number" }).responseDigest);
  assert.equal(new SpecReader(document()).operation("x", "POST", "/accounts/{a}"), null);
  assert.equal(digest(read()), digest(read()));
});

test("no change of a reviewed fact goes unnoticed, for any operation", () => {
  const zero = "0".repeat(64);
  const changes: readonly ((o: OperationSnapshot) => Partial<OperationSnapshot> | null)[] = [
    (o) => ({ responseDigest: zero === o.responseDigest ? "1" : zero }), (o) => ({ pathDigest: zero === o.pathDigest ? "1" : zero }),
    (o) => ({ permissions: [...o.permissions, "Extra Read"] }), (o) => (o.permissions.length ? { permissions: o.permissions.slice(1) } : null),
    (o) => (o.deprecated ? null : { deprecated: true }), (o) => ({ requiredHeaders: [...o.requiredHeaders, "x-new"] }), (o) => ({ responseTypes: [...o.responseTypes, "text/x"] }),
    (o) => ({ query: [...o.query, { name: "zz", required: true, min: null, max: null, schemaDigest: zero }] }),
    (o) => (o.query.length ? { query: o.query.map((q, i) => (i ? q : { ...q, schemaDigest: zero })) } : null), (o) => (o.query.length ? { query: o.query.slice(1) } : null),
  ];
  for (const operation of snapshot.operations) {
    changes.forEach((make, index) => {
      const over = make(operation);
      if (!over) return;
      const after = { ...snapshot, operations: snapshot.operations.map((o) => (o === operation ? { ...o, ...over } : o)) };
      assert.ok(findDrift(snapshot, after).some((each) => each.id === operation.id), `${operation.id}, change ${index}`);
    });
  }
});

test("the type and the values of an argument are part of the review", () => {
  const read = (query: object, path: object = { type: "string" }, name = "account_id") => new SpecReader({
    info: { version: "1" },
    paths: { [`/accounts/{${name}}`]: { get: { parameters: [{ in: "path", name, schema: path }, { in: "query", name: "status", schema: query }], responses: {} } } },
  }).operation("x", "GET", "/accounts/{account_id}")!;
  const base = read({ type: "string", enum: ["a", "b"] });
  assert.notEqual(read({ type: "string", enum: ["a"] }).query[0]!.schemaDigest, base.query[0]!.schemaDigest);
  assert.equal(read({ type: "string", enum: ["a", "b"], description: "new words" }).query[0]!.schemaDigest, base.query[0]!.schemaDigest);
  assert.notEqual(read({ type: "string", enum: ["a", "b"] }, { type: "integer" }).pathDigest, base.pathDigest);
  assert.equal(read({ type: "string", enum: ["a", "b"] }, { type: "string" }, "id").pathDigest, base.pathDigest, "the name in the schema does not matter");
});

test("an operation-level argument replaces the path default before drift comparison", () => {
  const operation = { in: "query", name: "limit", required: false, schema: { minimum: 1, maximum: 10 } };
  const make = (maximum: number, header: boolean) => new SpecReader({
    paths: {
      "/things": {
        parameters: [{ ...operation, required: true, schema: { maximum } }, { in: "header", name: "X-Test", required: header }],
        get: { parameters: [operation, { in: "header", name: "x-test" }], responses: {} },
      },
    },
  }).operation("items.list", "GET", "/things")!;
  const before = make(100, true);
  assert.deepEqual(before.query.map(({ required, min, max }) => [required, min, max]), [[false, 1, 10]]);
  assert.deepEqual(before.requiredHeaders, []);
  assert.deepEqual(before, make(200, false));
});

test("ambiguous registry snapshots cannot hide breaking drift", () => {
  const row = snapshot.operations[0]!;
  const duplicate = { ...snapshot, operations: [...snapshot.operations, { ...row, responseDigest: "0".repeat(64) }] };
  assert.throws(() => findDrift(snapshot, duplicate), /duplicate operation/);
  assert.throws(() => findDrift(duplicate, snapshot), /duplicate operation/);
  const incompatible = { ...snapshot, contract: "gefi.cloudflare.operations.v2" } as unknown as Snapshot;
  assert.throws(() => findDrift(snapshot, incompatible), /unsupported operation snapshot version/);
});

test("registry identity binds paging, typed queries, and the reviewed schema", () => {
  const row = OPERATIONS.get("d1.databases.list")!;
  const operations = [...OPERATIONS.values()];
  const withRow = (over: Partial<typeof row>) => operations.map((each) => each === row ? { ...row, ...over } : each);
  assert.notEqual(registryIdentity(withRow({ paging: { mode: "none" } }), snapshot.operations), REGISTRY_DIGEST);
  assert.notEqual(registryIdentity(withRow({ query: new Set([...row.query, "extra"]) }), snapshot.operations), REGISTRY_DIGEST);
  assert.notEqual(registryIdentity(operations, change({ requiredHeaders: ["x-review"] }).operations), REGISTRY_DIGEST);
  assert.equal(registryIdentity(withRow({ stateReason: "different wording" }), snapshot.operations), REGISTRY_DIGEST);
});

test("inherited query serialization changes block a previously reviewed operation", () => {
  const path = "/accounts/{account_id}";
  const read = (encoding: object, override: object[] = []) => new SpecReader({
    paths: {
      [path]: {
        parameters: [{ $ref: "#/components/parameters/labels" }],
        get: { parameters: override, responses: { 200: {} } },
      },
    },
    components: { parameters: { labels: { name: "labels", in: "query", schema: { type: "array", items: { type: "string" } }, ...encoding } } },
  }).operation("accounts.get", "GET", path)!;
  const reviewed = read({});
  assert.deepEqual(reviewed, read({ style: "form", explode: true, allowReserved: false }));
  const changed = read({ explode: false });
  assert.deepEqual([...quarantined(findDrift(
    { ...snapshot, operations: [reviewed] },
    { ...snapshot, operations: [changed] },
  ))], ["accounts.get"]);
  const override = [{ name: "labels", in: "query", schema: { type: "array", items: { type: "string" } } }];
  assert.deepEqual(read({ explode: false }, override), reviewed);
});

test("a change to a secondary success response blocks the operation", () => {
  const path = "/accounts/{account_id}/workers/scripts/{script_name}/content";
  const primary = { content: { "text/plain": {} } };
  const read = (responses: object) => new SpecReader({
    paths: { [path]: { get: { responses } } },
  }).operation("workers.scripts.content", "GET", path)!;
  const reviewed = read({ 200: primary, 204: {} });
  const current = read({ 200: primary, 204: { content: { "application/json": { schema: { type: "object" } } } } });
  assert.notEqual(read({ 200: primary }).responseDigest, read({ 201: primary }).responseDigest);
  assert.deepEqual(findDrift({ ...snapshot, operations: [reviewed] }, { ...snapshot, operations: [current] }),
    [{ id: "workers.scripts.content", kind: "response_changed", detail: "response schema differs", blocks: true }]);
});
