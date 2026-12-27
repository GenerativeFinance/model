// Checks for routes, DNS, transport security, firewall rules, Access and secrets.
import { digest } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import type { Preflight } from "../../plans/validate.ts";

interface Rule {
  readonly id: string;
  readonly manager: string;
  readonly action: string;
  readonly expression: string;
  readonly enabled: boolean;
}

/** Expressions that match every request. It finds the plain forms only; a reviewer must still read the rule. */
function matchesEverything(expression: string): boolean {
  const bare = expression.replace(/[()\s]/g, "").toLowerCase();
  return ["true", "notfalse", 'http.hostne""', 'http.request.uri.pathcontains"/"', 'starts_withhttp.request.uri.path,"/"', "ip.srcin{0.0.0.0/0::/0}"].includes(bare);
}

/** `*` alone, or in front of a whole top-level domain, takes the traffic of every host in the zone. */
function catchesForeignHosts(pattern: string): boolean {
  const host = pattern.split("/", 1)[0]!;
  return host.includes("*") && host.replace(/^\*\.?/, "").split(".").filter((label) => label !== "" && !label.includes("*")).length < 2;
}

export const edgePreflight: Preflight = (change, plan, inventory) => {
  const before = (change.expected?.state ?? null) as JsonObject | null;
  const desired = change.desired as JsonObject | null;
  if (desired === null) return [];
  const found: string[] = [];
  if (change.kind === "ruleset" && before !== null) {
    const old = before["rules"] as unknown as readonly Rule[];
    const next = desired["rules"] as unknown as readonly Rule[];
    if (desired["version"] !== before["version"]) found.push("ruleset_version_differs");
    if (desired["phase"] !== before["phase"]) found.push("ruleset_phase_differs");
    if (new Set(next.map((rule) => rule.id)).size !== next.length) found.push("rule_listed_twice");
    const foreign = (rules: readonly Rule[]): readonly Rule[] => rules.filter((rule) => rule.manager !== plan.manager);
    if (digest(foreign(old)) !== digest(foreign(next))) found.push("foreign_rule_changed");
    // A skip in front of a rule of another owner switches that rule off without touching it.
    const ahead = (rules: readonly Rule[]): string[] => rules.flatMap((rule, index) =>
      rule.manager === plan.manager && rule.enabled && rule.action === "skip" && foreign(rules.slice(index)).length > 0 ? [digest([rule, foreign(rules.slice(index))])] : []);
    if (ahead(next).some((item) => !ahead(old).includes(item))) found.push("foreign_rule_bypassed");
    if (next.some((rule) => rule.enabled && rule.action === "block" && matchesEverything(rule.expression))) found.push("policy_lockout");
  }
  if (change.kind === "access_policy" && before !== null) {
    const operators = before["operators"] as readonly string[];
    const include = desired["include"] as readonly string[];
    if (digest(operators) !== digest(desired["operators"])) found.push("operator_group_changed");
    if (before["decision"] === "allow" && (desired["decision"] !== "allow" || operators.some((item) => !include.includes(item)))) found.push("policy_lockout");
    if (desired["decision"] === "allow" && include.length === 0) found.push("policy_lockout");
  }
  if (change.kind === "access_app" && before !== null) {
    const policies = desired["policies"] as readonly string[];
    if (policies.length === 0) found.push("policy_lockout");
    if (desired["hostname"] !== before["hostname"]) found.push("hostname_changed");
    if (policies.some((item) => inventory.observe(item)?.project !== plan.project || inventory.observe(item)?.kind !== "access_policy")) found.push("dependency_missing");
  }
  if (change.kind === "dns_record" && before !== null && (desired["type"] !== before["type"] || desired["name"] !== before["name"])) found.push("dns_replacement");
  if (change.kind === "dns_record" && desired["type"] === "CNAME" && hostOf(desired["content"]) === hostOf(desired["name"])) found.push("dns_loop");
  if (change.kind === "worker_route" && catchesForeignHosts(String(desired["pattern"]))) found.push("route_too_broad");
  if (change.kind === "zone_setting" && before !== null && desired["setting"] !== before["setting"]) found.push("setting_differs");
  if (change.kind === "worker_route" || change.kind === "worker_domain") {
    const worker = inventory.named("worker", String(desired["worker"]));
    if (worker === null) found.push("dependency_missing");
    else if (worker.project !== plan.project) found.push("dependency_foreign");
    else if (worker.environment !== plan.environment) found.push("dependency_other_environment");
  }
  if (change.kind === "worker_secret") {
    const worker = inventory.observe(String(desired["worker"]));
    if (worker === null || worker.kind !== "worker") found.push("dependency_missing");
    else if (worker.project !== plan.project) found.push("dependency_foreign");
    if (before !== null && (before["worker"] !== desired["worker"] || before["name"] !== desired["name"])) found.push("setting_differs");
  }
  return found;
};

/** Seconds that resolvers may still answer with the old record. A provider reads `1` as automatic, which is 300. */
export function propagationSeconds(change: { kind: string; expected: { state: unknown } | null }): number {
  if (change.kind !== "dns_record" || change.expected === null) return 0;
  const ttl = Number((change.expected.state as { ttl?: unknown }).ttl);
  return ttl === 1 ? 300 : ttl;
}

/** DNS names have no letter case, and a dot at the end changes nothing. */
function hostOf(name: unknown): string {
  return String(name).trim().toLowerCase().replace(/\.$/, "");
}
