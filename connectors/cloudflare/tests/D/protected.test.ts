import assert from "node:assert/strict";
import { test } from "node:test";
import type { ChangeRequest } from "../../plans/plan.ts";
import { validatePlan } from "../../plans/validate.ts";
import { World } from "../../release/certification/world.ts";
import { copy, refuses } from "./helpers.ts";

function blockers(change: (world: World) => Partial<ChangeRequest>): string[] {
  const world = new World();
  return validatePlan(world.plan([change(world)]), world.cloud, world.policy, world.now, world.preflights()).blockers.map((item) => item.code);
}
const rules = (edit: (state: any) => void) => blockers((world) => {
  const desired = copy(world.cloud.observe("ref-rules")!.state);
  edit(desired);
  return { ref: "ref-rules", kind: "ruleset", action: "update", desired };
});
const mine = { id: "ref-rule-9", manager: "connector:demo", action: "log", expression: 'http.host eq "x.example"', enabled: true };

test("a shared ruleset keeps the rules, the order and the version of its other owner", () => {
  assert.deepEqual(rules((state) => state.rules.push(mine)), []);
  assert.deepEqual(rules((state) => state.rules.splice(1, 1)), ["foreign_rule_changed"]);
  assert.deepEqual(rules((state) => (state.rules[1].enabled = false)), ["foreign_rule_changed"]);
  assert.deepEqual(rules((state) => (state.version = 6)), ["ruleset_version_differs"]);
  assert.deepEqual(rules((state) => (state.phase = "http_ratelimit")), ["ruleset_phase_differs"]);
  assert.deepEqual(rules((state) => state.rules.push({ ...mine, id: "ref-rule-1" })), ["rule_listed_twice"]);
  assert.deepEqual(rules((state) => state.rules.unshift({ ...mine, action: "skip" })), ["foreign_rule_bypassed"]);
  assert.deepEqual(rules((state) => state.rules.push({ ...mine, action: "skip" })), []);
  assert.deepEqual(rules((state) => state.rules.push({ ...mine, action: "block", expression: "( TRUE )" })), ["policy_lockout"]);
});

test("Access changes cannot lock out the operators or drop every policy", () => {
  const policy = (desired: object) => blockers(() => ({
    ref: "ref-policy", kind: "access_policy", action: "update",
    desired: { name: "staff", decision: "allow", include: ["ref-group-staff", "ref-group-operators"], operators: ["ref-group-operators"], ...desired },
  }));
  assert.deepEqual(policy({ include: ["ref-group-operators"] }), []);
  assert.deepEqual(policy({ include: ["ref-group-staff"] }), ["policy_lockout"]);
  assert.deepEqual(policy({ decision: "deny" }), ["policy_lockout"]);
  assert.deepEqual(policy({ operators: [], include: ["ref-group-staff"] }), ["operator_group_changed", "policy_lockout"]);
  const app = (desired: object) => blockers(() => ({ ref: "ref-access", kind: "access_app", action: "update", desired: { name: "admin", hostname: "admin.demo.example", policies: ["ref-policy"], ...desired } }));
  assert.deepEqual(app({ name: "admin-2" }), []);
  assert.deepEqual(app({ policies: [] }), ["policy_lockout"]);
  assert.deepEqual(app({ hostname: "other.demo.example" }), ["hostname_changed"]);
  assert.deepEqual(app({ policies: ["ref-kv"] }), ["dependency_missing"]);
});

test("a DNS record keeps its name and type, and a route reaches only our own Worker", () => {
  const dns = (desired: object) => blockers(() => ({ ref: "ref-dns", kind: "dns_record", action: "update", desired: { type: "CNAME", name: "app.demo.example", content: "worker-b.demo.example", ttl: 120, proxied: true, ...desired } }));
  assert.deepEqual(dns({}), []);
  assert.deepEqual(dns({ name: "other.demo.example" }), ["dns_replacement"]);
  assert.deepEqual(dns({ type: "TXT" }), ["dns_replacement"]);
  const route = (worker: string) => blockers(() => ({ ref: "ref-route", kind: "worker_route", action: "update", desired: { pattern: "app.demo.example/*", worker } }));
  assert.deepEqual(route("worker-b"), []);
  assert.deepEqual(route("worker-nowhere"), ["dependency_missing"]);
});

test("weaker transport security is a critical risk, and a value must belong to its setting", () => {
  const world = new World();
  const tls = (value: string, setting = "min_tls_version") => world.plan([{ ref: "ref-tls", kind: "zone_setting", action: "update", desired: { setting, value } }]);
  assert.equal(tls("1.3").risk, "high");
  assert.equal(tls("1.0").risk, "critical");
  refuses("invalid", () => tls("strict"));
  assert.deepEqual(blockers(() => ({ ref: "ref-tls", kind: "zone_setting", action: "update", desired: { setting: "ssl", value: "strict" } })), ["setting_differs"]);
});

test("a secret is named by its vault version, and there is no field for a value", () => {
  const world = new World();
  const desired = { worker: "ref-a", name: "SIGNING_SEED", vaultRef: "ref-vault-item", vaultVersion: 2 };
  const rotate = (more: object): Partial<ChangeRequest> => ({ ref: "ref-secret", kind: "worker_secret", action: "rotateSecret", desired: { ...desired, ...more } });
  refuses("invalid", () => world.plan([rotate({ value: "x" })]));
  assert.deepEqual(blockers(() => rotate({ name: "OTHER_SEED" })), ["setting_differs"]);
  assert.deepEqual(blockers(() => rotate({ worker: "ref-foreign" })), ["dependency_foreign", "setting_differs"]);
  const { report } = world.approved([rotate({})]);
  assert.equal(report.state, "verified");
  assert.equal(report.claims.secretValueVerified, false);
});

const planned = (change: (world: World) => Partial<ChangeRequest>, more = {}) => {
  const world = new World();
  return world.plan([change(world)], more);
};

test("a softer firewall and a wider circle of people are named as critical before anybody approves", () => {
  const firewall = (edit: (state: any) => void) => planned((world) => {
    const desired = copy(world.cloud.observe("ref-rules")!.state);
    edit(desired);
    return { ref: "ref-rules", kind: "ruleset", action: "update", desired };
  }).risk;
  // Rule 3 asks visitors of /admin for a challenge.
  for (const edit of [
    (state: any) => state.rules.splice(2, 1), (state: any) => (state.rules[2].enabled = false), (state: any) => (state.rules[2].action = "log"),
    (state: any) => (state.rules[2].expression = "false"), (state: any) => state.rules.push({ ...mine, action: "skip" }),
  ]) assert.equal(firewall(edit), "critical");
  assert.equal(firewall((state) => (state.rules[2].action = "block")), "high");
  // The same skipping rule after the challenge spares nobody. Before it, it does.
  const moved = (from: number, to: number) => {
    const world = new World();
    const state = copy(world.cloud.observe("ref-rules")!.state) as any;
    state.rules.splice(from, 0, { ...mine, action: "skip" });
    world.cloud.meddle("ref-rules", { state });
    const desired = copy(state);
    desired.rules.splice(to, 0, ...desired.rules.splice(from, 1));
    return world.plan([{ ref: "ref-rules", kind: "ruleset", action: "update", desired }]).risk;
  };
  assert.equal(moved(3, 2), "critical");
  assert.equal(moved(2, 3), "high");
  assert.equal(moved(2, 1), "critical", "it now comes before the block of rule 2");
  assert.equal(firewall((state) => state.rules.push(mine)), "high");
  // Rule 1 only writes a log line, so nothing gets softer without it.
  assert.equal(firewall((state) => state.rules.splice(0, 1)), "high");

  const policy = (include: string[], decision = "allow") => planned(() => ({ ref: "ref-policy", kind: "access_policy", action: "update", desired: { name: "staff", decision, include, operators: ["ref-group-operators"] } })).risk;
  assert.equal(policy(["ref-group-operators"]), "high");
  assert.equal(policy(["ref-group-operators", "ref-group-staff", "ref-group-guests"]), "critical");
  const world = new World();
  world.cloud.meddle("ref-policy", { state: { ...(world.cloud.observe("ref-policy")!.state as object), decision: "deny" } as never });
  const opened = { name: "staff", decision: "allow", include: ["ref-group-staff", "ref-group-operators"], operators: ["ref-group-operators"] };
  assert.equal(world.plan([{ ref: "ref-policy", kind: "access_policy", action: "update", desired: opened }]).risk, "critical");
  const barred = (include: string[]) => world.plan([{ ref: "ref-policy", kind: "access_policy", action: "update", desired: { ...opened, decision: "deny", include } }]).risk;
  assert.equal(barred(["ref-group-operators"]), "critical", "the group that is left out is no longer kept out");
  assert.equal(barred(["ref-group-operators", "ref-group-staff"]), "high");

  // A rule that runs a managed ruleset stops what the ruleset stops.
  const managed = (edit: (rules: any[]) => void) => {
    const edge = new World();
    const state = copy(edge.cloud.observe("ref-rules")!.state) as any;
    state.rules.push({ ...mine, action: "execute" });
    edge.cloud.meddle("ref-rules", { state });
    const desired = copy(state);
    edit(desired.rules);
    return edge.plan([{ ref: "ref-rules", kind: "ruleset", action: "update", desired }]).risk;
  };
  for (const edit of [(rules: any[]) => rules.splice(3, 1), (rules: any[]) => (rules[3].enabled = false), (rules: any[]) => (rules[3].expression = "false"), (rules: any[]) => (rules[3].action = "log")]) {
    assert.equal(managed(edit), "critical");
  }
  assert.equal(managed((rules) => rules.splice(0, 1)), "high");
});

test("a route cannot take the hosts of the whole zone, and a record cannot point at itself", () => {
  const route = (pattern: string) => blockers(() => ({ ref: "ref-route", kind: "worker_route", action: "update", desired: { pattern, worker: "worker-b" } }));
  for (const pattern of ["*/*", "*.example/*", "*example/*", "*.*/*", "*.*.example/*"]) assert.deepEqual(route(pattern), ["route_too_broad"], pattern);
  for (const pattern of ["app.demo.example/*", "*.demo.example/*", "*demo.example/a*"]) assert.deepEqual(route(pattern), [], pattern);
  const loop = { type: "CNAME", name: "app.demo.example", content: "app.demo.example", ttl: 120, proxied: true };
  for (const content of ["app.demo.example", "app.demo.example.", "APP.Demo.example"]) {
    assert.deepEqual(blockers(() => ({ ref: "ref-dns", kind: "dns_record", action: "update", desired: { ...loop, content } })), ["dns_loop"], content);
  }
});
