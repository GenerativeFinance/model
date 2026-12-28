// The 18 tools of model#59, as the issue describes them and not as the code does. Every field of every request is damaged once. integration: mock
import assert from "node:assert/strict";
import { test } from "node:test";
import { TOOL_NAMES, TOOLS, type Json, type Ports, type ToolHandlers, type ToolName } from "../../index.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import { digest } from "../../policy/canonical.ts";
import { stamp } from "../../policy/shape.ts";
import { Attacks } from "./attacks.ts";
import { NOW } from "./world.ts";

const D = digest("x");
const page = { limit: 20 };
const window = { start: stamp(NOW - 3600), end: stamp(NOW) };
const change = { planDigest: D, approvalRef: "approval-x", idempotencyKey: "key-0000000000000001" };
/** Name, classes, whether it returns pages, and requests in every form that the table of the issue names. */
const TABLE: readonly (readonly [ToolName, string, boolean, ...object[]])[] = [
  ["cf_capabilities", "R", true, { page }],
  ["cf_verify_identity", "S", false, {}],
  ["cf_list", "R", true, { kind: "worker", page }],
  ["cf_search", "R", true, { kinds: ["worker"], prefix: "worker", page }],
  ["cf_inspect", "RS", true, { ref: "worker-a", view: "summary" }, { ref: "worker-a", view: "versions", page }],
  ["cf_worker_source", "S", false, { ref: "worker-a", expectedRevision: D }],
  ["cf_metrics", "R", true, { refs: ["worker-a"], metric: "requests", window, bucketSeconds: 3600, page }],
  ["cf_events", "S", true, { ref: "worker-a", category: "deployment", window, page }],
  ["cf_cost", "S", true, { accountRef: "acct-a", window, mode: "reported", page }],
  ["cf_health", "R", false, { ref: "worker-a", checkId: "ready", window }],
  ["cf_assess", "S", true, { snapshotDigest: D, ruleSetDigest: D, page }],
  ["cf_plan", "P", false, { action: "create", parentRef: "acct-a", desiredDigest: D, baseDigest: D }, { action: "deploy", ref: "worker-a", desiredDigest: D, baseDigest: D }, { action: "remediate", ref: "worker-a", findingId: "finding-one", desiredDigest: D, baseDigest: D }],
  ["cf_validate", "P", false, { planDigest: D }],
  ["cf_apply", "DHX", false, change],
  ["cf_deploy", "DH", false, { ...change, bundleDigest: D }],
  ["cf_rollback", "H", false, { ...change, versionRef: "version-one" }],
  ["cf_job", "RH", false, { jobRef: "job-one", action: "status" }, { jobRef: "job-one", action: "stop" }],
  ["cf_incident", "PH", false, { mode: "draft", findingRefs: ["finding-one"], timelineDigest: D }, { mode: "submit", findingRefs: ["finding-one"], timelineDigest: D, approvalRef: "approval-x" }],
]; // prettier-ignore

/** Values that no field of the catalogue may take. `null` is missing here on purpose: it is tried as well. */
const WRONG: readonly unknown[] = [null, true, 1.5, -1, Number.NaN, Infinity, 2 ** 60, "", " ", "\0", "x".repeat(300_000), "https://api.example.com/client/v4", "SELECT 1; --", [], [[]], {}, { $ne: null }];
type Path = readonly (string | number)[];
const paths = (value: unknown, at: Path = []): Path[] =>
  value !== null && typeof value === "object" ? [...(at.length > 0 ? [at] : []), ...Object.entries(value).flatMap(([key, item]) => paths(item, [...at, Array.isArray(value) ? Number(key) : key]))] : [at];
const at = (root: any, path: Path): any => path.reduce((value, key) => value[key], root);
function edited(input: object, path: Path, edit: (parent: any, key: string | number) => void): object {
  const copy = structuredClone(input);
  edit(at(copy, path.slice(0, -1)), path.at(-1)!);
  return copy;
}

test("the catalogue is the one of the issue", () => {
  assert.deepEqual([...TOOL_NAMES].sort(), TABLE.map(([name]) => name).sort());
  for (const [name, classes, paged] of TABLE) {
    assert.deepEqual([[...TOOLS[name].privileges].sort().join(""), TOOLS[name].paged, TOOLS[name].mutates], [[...classes].sort().join(""), paged, ["cf_apply", "cf_deploy", "cf_rollback"].includes(name)], name);
  }
});

test("a damaged request reaches no handler and no provider, whichever field is damaged", async (t) => {
  const s = await new Attacks().ready();
  const { x } = s;
  t.after(x.close);
  let ran = 0;
  const handlers = Object.fromEntries(TOOL_NAMES.map((tool) => [tool, async () => { ran++; throw new ConnectorError("dependency_missing"); }])) as unknown as ToolHandlers;
  const ports: Ports = { ...x.ports, handlers, plans: { get: async () => null as Json } };
  const context = x.context("demo-gefi", "agent");
  const call = (tool: string, input: object) => x.call(tool, input, context, ports);
  const real = (input: object): object => JSON.parse(JSON.stringify(input).replace(/"(worker-a|acct-a)"/g, (_, alias: string) => JSON.stringify(x.w.ref(alias))));
  const before = x.w.provider.calls.length;
  let tried = 0;
  const wrong: string[] = [];
  const refused = async (tool: ToolName, what: string, input: object, expected = "request_malformed"): Promise<void> => {
    tried++;
    const reason = ((await call(tool, input)) as { error?: { reason?: string } }).error?.reason;
    if (reason !== expected) wrong.push(`${tool} ${what}: ${reason}`);
  };
  for (const [tool, , , ...forms] of TABLE) {
    for (const form of forms) {
      const input = real(form);
      // Whole requests are understood. A refusal for another reason is the policy's.
      const plain = (await call(tool, input)) as { error?: { reason?: string } };
      assert.notEqual(plain.error?.reason, "request_malformed", tool);
      await refused(tool, "extra field", { ...input, extra: 1 });
      for (const more of ["approved", "url", "sql", "token", "accountId", "principal", "__proto__"]) await refused(tool, more, JSON.parse(`{"${more}":"x",${JSON.stringify(input).slice(1)}`.replace(",}", "}")));
      for (const path of paths(input)) {
        const name = path.join(".");
        if (typeof path.at(-1) === "string") await refused(tool, `without ${name}`, edited(input, path, (parent, key) => delete parent[key]));
        const old = at(input, path);
        for (const value of WRONG) {
          // A prefix is any text of up to 64 characters. It is compared letter by letter and runs nowhere.
          if (name === "prefix" && typeof value === "string" && /^[ -~]{1,64}$/.test(value)) continue;
          const large = typeof value === "string" && value.length > 100_000;
          await refused(tool, `${name} = ${String(JSON.stringify(value)).slice(0, 30)}`, edited(input, path, (parent, key) => (parent[key] = value)), large ? "request_too_large" : undefined);
        }
        if (old !== null && typeof old === "object" && !Array.isArray(old)) await refused(tool, `${name} with more`, edited(input, path, (parent, key) => (parent[key].extra = 1)));
      }
    }
  }
  assert.deepEqual(wrong, []);
  assert.ok(tried > 1200, String(tried));
  t.diagnostic(`${tried} damaged requests, ${ran} runs of a handler, all by whole requests`);
  const after = ran;
  for (const tool of ["cf_execute", "cf_api", "CF_LIST", "cf_list ", "constructor", "__proto__", ""]) assert.equal(((await call(tool, {})) as { error?: { reason?: string } }).error?.reason, "unknown_tool", tool);
  assert.equal(ran, after);
  assert.equal(x.w.provider.calls.length, before);
});
