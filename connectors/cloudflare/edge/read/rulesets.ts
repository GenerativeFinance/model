import { compareText } from "../../inventory/canonical.ts";
import type { OperationId } from "../../inventory/operations.ts";
import { keep, type Keeping } from "../../inventory/ports.ts";
import type { Place, Scan } from "../../inventory/scan.ts";
import { bool, isRecord, list, oneOf, rec, str } from "../../inventory/text.ts";
import type { Ref } from "../../inventory/types.ts";
import { reachOf, reachText } from "./expression.ts";

/**
 * Request phases whose execution order the provider documents, in that order (Ruleset Engine phases list, read
 * 2026-12-24). Within a phase, account rulesets run before zone rulesets.
 */
export const ORDERED_PHASES = [
  "http_request_dynamic_redirect",
  "http_request_sanitize",
  "http_request_transform",
  "http_config_settings",
  "http_request_origin",
  "ddos_l7",
  "http_request_firewall_custom",
  "http_ratelimit",
  "http_request_firewall_managed",
  "http_request_sbfm",
] as const;

/** Phases of the pinned API schema. One outside this list is reported as unknown instead of being guessed at. */
export const KNOWN_PHASES = [
  ...ORDERED_PHASES,
  "ddos_l4",
  "http_custom_errors",
  "http_log_custom_fields",
  "http_request_cache_settings",
  "http_request_late_transform",
  "http_request_redirect",
  "http_response_cache_settings",
  "http_response_compression",
  "http_response_firewall_custom",
  "http_response_firewall_managed",
  "http_response_headers_transform",
  "magic_transit",
  "magic_transit_ids_managed",
  "magic_transit_managed",
  "magic_transit_ratelimit",
] as const;
const KINDS = ["managed", "custom", "root", "zone"] as const;
const ACTIONS = [
  "allow", "block", "challenge", "compress_response", "ddos_dynamic", "execute", "force_connection_close", "js_challenge", "log", "log_custom_field",
  "managed_challenge", "redirect", "rewrite", "route", "score", "serve_error", "set_cache_control", "set_cache_settings", "set_cache_tags", "set_config",
  "skip", "transform_response_html",
] as const;

interface RulesetOperations {
  readonly list: OperationId;
  readonly get: OperationId;
}
const ZONE: RulesetOperations = { list: "rulesets.zone_list", get: "rulesets.zone_get" };
const ACCOUNT: RulesetOperations = { list: "rulesets.account_list", get: "rulesets.account_get" };

/** Rulesets of one zone or account. Expressions can hold paths, tokens or addresses, so rules leave only as digests. */
export async function readRulesets(scan: Scan, place: Place, owner: Ref, keeping: Keeping): Promise<void> {
  const operations = place.zone === undefined ? ACCOUNT : ZONE;
  const rulesets = await scan.enumerate({ operation: operations.list, place, idOf: (item) => str(item, "id") });
  for (const item of rulesets.items) {
    const id = str(item, "id") as string;
    const phase = oneOf(str(item, "phase"), KNOWN_PHASES);
    const kind = oneOf(str(item, "kind"), KINDS);
    const policy = scan.add(place, operations.list, rulesets.cell, {
      kind: "security_policy",
      id,
      label: `${kind ?? "unknown"} ruleset`,
      attrs: { policy_type: "ruleset", ruleset_kind: kind, phase: phase === "other" ? "unknown" : phase, version: str(item, "version") },
    }, item);
    if (phase === "other" || phase === null) scan.gap("unknown_type", "security_policy", place, operations.list, policy);
    // `root` and `zone` rulesets are phase entry points. `custom` and `managed` act only where something executes them.
    if (kind === "root" || kind === "zone") scan.link(owner, "protected_by", policy, operations.list);
    if (kind === "managed") continue;
    await readRules(scan, place, policy, id, str(item, "version"), operations.get, keeping);
  }
}

/**
 * What a rule does beyond its action, one entry for each rule: the phases that a skip leaves out (`current` is the rest of
 * its own ruleset), or whether an executed ruleset only logs. A form that is not fully understood is `unknown`.
 */
function effectOf(rule: Record<string, unknown>): string {
  const action = str(rule, "action");
  const parameters = rec(rule, "action_parameters");
  const has = (name: string): boolean => Object.hasOwn(parameters, name);
  if (action === "skip") {
    const phases = list(parameters, "phases");
    const known = phases.every((phase) => typeof phase === "string" && (KNOWN_PHASES as readonly string[]).includes(phase));
    const current = str(parameters, "ruleset") === "current";
    if (!known || (has("phases") && !Array.isArray(parameters["phases"])) || has("products") || has("rulesets") || has("rules") || (has("ruleset") && !current) || (phases.length === 0 && !current)) return "unknown";
    return `skips:${[...new Set([...(phases as string[]), ...(current ? ["current"] : [])])].sort(compareText).join(",")}`;
  }
  if (action !== "execute") return "none";
  if (!has("overrides")) return "acts";
  const overrides = rec(parameters, "overrides");
  // An override of single rules or categories leaves the others as they are, so the whole is neither.
  const whole = Object.keys(overrides).every((key) => key === "action");
  return whole && str(overrides, "action") === "log" ? "logs_only" : "unknown";
}

async function readRules(scan: Scan, place: Place, policy: Ref, id: string, version: string | null, operation: OperationId, keeping: Keeping): Promise<void> {
  const detail = await scan.single(operation, place, { path: { ruleset_id: id }, subject: policy });
  if (detail === null) return;
  // Between the list and this read the ruleset may have been republished. Mixing versions would describe neither.
  if (str(detail, "version") !== version) {
    scan.gap("conflict", "security_policy", place, operation, policy);
    return;
  }
  const rules = list(detail, "rules").filter(isRecord);
  const actions = rules.map((rule) => {
    const action = oneOf(str(rule, "action"), ACTIONS) ?? "unknown";
    return bool(rule, "enabled") === false ? `${action} (disabled)` : action;
  });
  const digest = await keep(
    rules.map((rule) => ({
      id: str(rule, "id"),
      version: str(rule, "version"),
      action: str(rule, "action"),
      enabled: bool(rule, "enabled"),
      expression: str(rule, "expression"),
      parameters: rule["action_parameters"] ?? null,
    })),
    keeping,
  );
  const zones = place.zone === undefined ? place.account.zones.map((zone) => zone.alias) : [place.zone.alias];
  const names = new Set([null, ...zones].flatMap((zone) => (["dns_record", "domain", "zone"] as const).flatMap((kind) => scan.builder.ofKind(kind, place.account.alias, zone))).map((ref) => scan.builder.node(ref)?.label.toLowerCase()));
  const shown = (host: string): boolean => names.has(host);
  // Order is precedence, so the list keeps the provider's order.
  scan.builder.extend(policy, { attrs: { rules: rules.length, actions, effects: rules.map(effectOf), scopes: rules.map((rule) => reachText(reachOf(str(rule, "expression")), shown)), rule_digest: digest } });
  const executed = new Set(
    rules.filter((rule) => str(rule, "action") === "execute").flatMap((rule) => str(rec(rule, "action_parameters"), "id") ?? []),
  );
  for (const target of [...executed].sort(compareText)) {
    scan.refer(policy, "executes", place, { kind: "security_policy", by: "id", value: target }, operation);
  }
}
