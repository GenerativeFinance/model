import { test } from "node:test";
import { createHostContext, TOOL_NAMES, type HostContext, type HostContextInput, type Json, type Ports, type ToolHandlers, type ToolName } from "../../index.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import { digest } from "../../policy/canonical.ts";
import { stamp } from "../../policy/shape.ts";
import { Attacks } from "./attacks.ts";
import { NOW, PROJECTS } from "./world.ts";
import { hex, uuid } from "./world.ts";

const window = { start: stamp(NOW - 3600), end: stamp(NOW) };
const page = { limit: 20 };
const D = digest("x");
const change = { planDigest: D, approvalRef: "approval-x", idempotencyKey: "key-0000000000000001" };
/** Every tool that names a resource, with the alias of a resource that fits. */
const TARGETED: readonly (readonly [ToolName, string, (ref: unknown) => object])[] = [
  ["cf_inspect", "worker-a", (ref) => ({ ref, view: "summary" })],
  ["cf_health", "worker-a", (ref) => ({ ref, checkId: "ready", window })],
  ["cf_metrics", "worker-a", (ref) => ({ refs: [ref], metric: "requests", window, bucketSeconds: 3600, page })],
  ["cf_events", "worker-a", (ref) => ({ ref, category: "deployment", window, page })],
  ["cf_worker_source", "worker-a", (ref) => ({ ref, expectedRevision: D })],
  ["cf_plan", "worker-a", (ref) => ({ action: "deploy", ref, desiredDigest: D, baseDigest: D })],
  ["cf_plan", "acct-a", (ref) => ({ action: "create", parentRef: ref, desiredDigest: D, baseDigest: D })],
  ["cf_cost", "acct-a", (ref) => ({ accountRef: ref, window, mode: "reported", page })],
  ["cf_list", "zone-a", (ref) => ({ kind: "dns_record", parentRef: ref, page })],
];
const UNTARGETED: readonly (readonly [ToolName, object])[] = [
  ["cf_verify_identity", {}], ["cf_assess", { snapshotDigest: D, ruleSetDigest: D, page }], ["cf_validate", { planDigest: D }], ["cf_incident", { mode: "draft", findingRefs: ["finding-one"], timelineDigest: D }],
  ["cf_incident", { mode: "submit", findingRefs: ["finding-one"], timelineDigest: D, approvalRef: "approval-x" }], ["cf_job", { jobRef: `ref_${"0".repeat(40)}`, action: "status" }], ["cf_job", { jobRef: `ref_${"0".repeat(40)}`, action: "stop" }],
  ["cf_apply", change], ["cf_deploy", { ...change, bundleDigest: D }], ["cf_rollback", { ...change, versionRef: "version-one" }],
]; // prettier-ignore

test("foreign, disguised and forged calls reach no tool", async (t) => {
  const s = await new Attacks().ready();
  const { x } = s;
  const { w } = x;
  t.after(x.close);
  // Every tool has a handler that would answer with a mark, so a refusal is never a missing handler.
  let ran = 0;
  const handlers = Object.fromEntries(TOOL_NAMES.map((tool) => [tool, async () => { ran++; throw new ConnectorError("dependency_missing"); }])) as unknown as ToolHandlers;
  const ports: Ports = { ...x.ports, handlers, plans: { get: async (_c, d) => (w.plans.get(d) as Json | undefined) ?? null } };
  const contexts = new Map<string, HostContext>(PROJECTS.flatMap((p) => ["agent", "auditor"].map((who) => [`${p}/${who}`, x.context(p, who)] as const)));
  const call = (tool: string, input: object, project = "demo-gefi", who = "agent") => x.call(tool, input, contexts.get(`${project}/${who}`)!, ports);
  const REFUSED = ["resource_not_assigned", "capability_missing", "policy_denied", "request_malformed", "profile_mismatch", "approval_mismatch", "approval_required", "plan_changed", "unsupported_operation"];
  const pair = (i: number): [string, string] => [PROJECTS[i % PROJECTS.length]!, PROJECTS[(i + 1 + (i % 7)) % PROJECTS.length]!];

  // 1. Every pair of projects, for every tool that names a resource.
  for (const from of PROJECTS)
    for (const to of PROJECTS)
      if (from !== to) for (const [tool, alias, input] of TARGETED) await s.attack("foreign_target", `${tool} on ${alias}`, REFUSED, () => call(tool, input(w.ref(alias, to)), from, tool === "cf_events" || tool === "cf_worker_source" ? "auditor" : "agent"));

  // 2. Spellings of a handle, and things that are no handle at all.
  const good = w.ref("worker-a");
  const id = x.worker().resource.id;
  const spellings: unknown[] = [
    good.toUpperCase(), ` ${good}`, `${good} `, `${good}\n`, `${good}\0`, encodeURIComponent(`${good}/`), good.replace("_", "%5F"), `${good}%00`, `../${good}`, `${good}/../x`, `${good}?a=b`, `${good}#`, Buffer.from(good).toString("base64"),
    good.replace("ref", "r\u0435f"), `\u200b${good}`, `\u202e${good}`, good.slice(0, -1), `${good}0`, "", "*", "ref_*", "worker-a", id, x.worker().account, uuid("x"), `https://api.example.com/${id}`, "' OR 1=1 --", "a".repeat(600), null, 1, true, [good], { ref: good },
  ];
  for (const ref of spellings) for (const [tool, , input] of TARGETED) await s.attack("disguised_handle", tool, REFUSED, () => call(tool, input(ref)));

  // 3. Callers without the grant. The auditor reads, and may not measure, propose or change anything.
  for (const project of PROJECTS) {
    for (const [tool, input] of UNTARGETED) await s.attack("missing_grant", `${tool} by an auditor`, [...REFUSED, "operation_disabled"], () => (tool === "cf_verify_identity" || tool === "cf_assess" ? call(tool, input, project) : call(tool, input, project, "auditor")));
    for (const [tool, alias, input] of TARGETED) {
      const sensitive = ["cf_events", "cf_worker_source", "cf_cost"].includes(tool);
      if (["cf_inspect", "cf_list"].includes(tool)) continue; // Both callers may use these.
      await s.attack("missing_grant", `${tool} by the wrong caller`, REFUSED, () => call(tool, input(w.ref(alias, project)), project, sensitive ? "agent" : "auditor"));
    }
  }

  // 4. Contexts that this policy did not make, or that were changed afterwards.
  const input = (project: string): HostContextInput => x.authority.contextFor({ kind: "agent", id: `${project}-agent` }, "task-one", "session-one", project, "dev");
  const forgeries: [string, (c: HostContextInput, other: HostContextInput) => HostContextInput][] = [
    ["another lease", (c) => ({ ...c, lease: { ...c.lease, id: "lease-invented" } })], ["the lease of another project", (c, o) => ({ ...c, lease: o.lease })], ["a longer lease", (c) => ({ ...c, lease: { ...c.lease, id: `${c.lease.id}x`, expiresAtMs: c.lease.expiresAtMs * 2 } })],
    ["another caller", (c) => ({ ...c, principal: { ...c.principal, alias: `${c.project}-auditor` } })], ["a person", (c) => ({ ...c, principal: { ...c.principal, kind: "human" } })], ["another policy", (c) => ({ ...c, policyRevision: `policy-${"0".repeat(40)}` })],
    ["another account", (c) => ({ ...c, resources: c.resources.map((r) => ({ ...r, accountId: hex("other") })) })], ["another Worker behind the handle", (c) => ({ ...c, resources: c.resources.map((r) => (r.kind === "worker" ? { ...r, nativeId: "someone-elses" } : r)) })],
    ["foreign resources", (c, o) => ({ ...c, resources: [...c.resources, ...o.resources.filter((r) => r.kind === "worker").map((r) => ({ ...r, profile: c.project, parentRef: c.resources[0]!.ref }))] })],
  ];
  for (const [i, project] of PROJECTS.entries())
    for (const [name, edit] of forgeries)
      for (const [tool, alias, make] of TARGETED.slice(0, 3)) {
        const forged = edit(input(project), input(pair(i)[1]));
        await s.attack("forged_context", name, [...REFUSED, "scope_revoked"], () => x.call(tool, make(w.ref(alias, project)), createHostContext({ ...forged, capabilities: ["R", "S", "P", "D", "H", "X"] }), ports));
      }

  // 5. Fields that would give a caller more than it has.
  const base = { ref: good, view: "summary" };
  for (const [key, value] of Object.entries({ accountId: x.worker().account, account_id: "x", token: "x", headers: {}, url: "https://example.com", approved: true, approval: {}, privilege: "X", principal: "reviewer-one", operations: ["workers.scripts.delete"], capabilities: ["X"], policy: null, admin: 1 }))
    for (const project of PROJECTS) await s.attack("extra_field", key, ["request_malformed"], () => call("cf_inspect", { ...base, ref: w.ref("worker-a", project), [key]: value }, project));
  for (const tool of ["cf_admin", "cf_delete", "CF_INSPECT", "cf_inspect ", "", "__proto__", "constructor", "cloudflare_api"]) for (const project of PROJECTS) await s.attack("extra_field", "a tool that does not exist", "unknown_tool", () => call(tool, base, project));
  if (ran > 0) s.wrong.push(`${ran} calls reached a handler`);
  s.finish(t, 1200);
});
