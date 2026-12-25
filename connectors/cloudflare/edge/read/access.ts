import { compareText } from "../../inventory/canonical.ts";
import { keep, type Keeping } from "../../inventory/ports.ts";
import type { Place, Scan } from "../../inventory/scan.ts";
import { bool, isRecord, list, num, oneOf, str } from "../../inventory/text.ts";
import type { Ref } from "../../inventory/types.ts";

const DECISIONS = ["allow", "deny", "non_identity", "bypass"] as const;
const APP_TYPES = [
  "self_hosted", "saas", "ssh", "vnc", "rdp", "app_launcher", "warp", "biso", "bookmark", "dash_sso", "infrastructure", "mcp", "mcp_portal", "proxy_endpoint",
] as const;
/** Selector names of an Access rule. The values are people, groups and addresses, and never leave the adapter. */
const SELECTORS = [
  "any_valid_service_token", "auth_context", "auth_method", "azureAD", "certificate", "common_name", "device_posture", "email", "email_domain", "email_list",
  "everyone", "external_evaluation", "geo", "github-organization", "group", "gsuite", "ip", "ip_list", "linked_app_token", "login_method", "oidc", "okta", "saml",
  "service_token",
] as const;

export async function readAccess(scan: Scan, place: Place, account: Ref, keeping: Keeping): Promise<void> {
  const policies = await scan.enumerate({ operation: "access.policies", place, idOf: (item) => str(item, "id") });
  for (const item of policies.items) {
    scan.add(place, "access.policies", policies.cell, {
      kind: "security_policy",
      id: str(item, "id") as string,
      // Policy names often name a person or a team. The label is generic and the digest shows a change.
      label: "access policy",
      attrs: {
        policy_type: "access_policy",
        decision: oneOf(str(item, "decision"), DECISIONS),
        selectors: selectorsOf(item),
        rule_digest: await keep([list(item, "include"), list(item, "exclude"), list(item, "require")], keeping),
        session_duration: str(item, "session_duration"),
      },
    }, item);
  }
  const apps = await scan.enumerate({ operation: "access.apps", place, idOf: (item) => str(item, "id") });
  for (const item of apps.items) {
    const type = oneOf(str(item, "type"), APP_TYPES);
    const attached = list(item, "policies").map((policy) => (isRecord(policy) ? { id: str(policy, "id"), reusable: bool(policy, "reusable") === true } : { id: typeof policy === "string" ? policy : null, reusable: false }));
    const app = scan.add(place, "access.apps", apps.cell, {
      kind: "security_policy",
      id: str(item, "id") as string,
      label: `${type ?? "unknown"} access app`,
      attrs: { policy_type: "access_app", app_type: type, session_duration: str(item, "session_duration"), policies: attached.length },
    }, item);
    scan.link(account, "protected_by", app, "access.apps");
    for (const [index, { id, reusable }] of attached.entries()) {
      // The account list holds reusable policies only. One that belongs to this app alone is not missing from it.
      if (id === null) scan.gap("malformed", "security_policy", place, "access.apps", app);
      else scan.refer(app, "executes", place, { kind: "security_policy", by: "id", value: id }, "access.apps", { precedence: index + 1 }, reusable ? undefined : "unknown");
    }
    protectHosts(scan, place, app, hostsOf(item));
  }
}

/** Every place an app says it guards. `destinations` is the newer form of the two older fields. */
function hostsOf(item: Record<string, unknown>): ReadonlySet<string> {
  const destinations = list(item, "destinations").map((entry) => (isRecord(entry) ? (str(entry, "uri") ?? "/") : "/"));
  return new Set([str(item, "domain"), ...list(item, "self_hosted_domains"), ...destinations].flatMap((host) => (host === null ? [] : typeof host === "string" ? host : "/")));
}

/** Which host an app guards is known only from an exact host match. A path, a wildcard or a private target is left open. */
function protectHosts(scan: Scan, place: Place, app: Ref, domains: ReadonlySet<string>): void {
  let open = false;
  for (const domain of domains) {
    const exact = !domain.includes("/") && !domain.includes("*");
    const hosts = exact ? servedHosts(scan, place.account.alias, domain) : [];
    if (hosts.length === 0) open = true;
    for (const host of hosts) scan.builder.addEdge(host, "protected_by", app, scan.derived("access_exact_host"));
  }
  if (open) scan.gap("link_missing", "domain", place, "access.apps", app);
}

/** Hostnames that something serves. A registration of the same name is ownership, not traffic. */
export function servedHosts(scan: Scan, account: string, name: string): readonly Ref[] {
  return scan.builder.named(account, "domain", name).filter((host) => scan.builder.node(host)?.attrs["source"] !== "registrar");
}

function selectorsOf(policy: Record<string, unknown>): readonly string[] {
  const names = new Set<string>();
  for (const part of ["include", "exclude", "require"]) {
    for (const rule of list(policy, part)) {
      if (!isRecord(rule)) continue;
      for (const key of Object.keys(rule)) names.add(`${part}:${oneOf(key, SELECTORS)}`);
    }
  }
  return [...names].sort(compareText);
}

const GATEWAY_ACTIONS = [
  "allow", "block", "egress", "forward", "isolate", "l4_override", "noisolate", "noscan", "off", "on", "override", "quarantine", "redirect", "resolve",
  "safesearch", "scan", "ytrestricted",
] as const;

export async function readGateway(scan: Scan, place: Place, account: Ref, keeping: Keeping): Promise<void> {
  const rules = await scan.enumerate({ operation: "gateway.rules", place, idOf: (item) => str(item, "id") });
  for (const item of rules.items) {
    // Traffic, identity and posture expressions name destinations and people. Their digest is enough to see a change.
    const rule = scan.add(place, "gateway.rules", rules.cell, {
      kind: "security_policy",
      id: str(item, "id") as string,
      label: "gateway rule",
      attrs: {
        policy_type: "gateway_rule",
        actions: [oneOf(str(item, "action"), GATEWAY_ACTIONS) ?? "unknown"],
        enabled: bool(item, "enabled"),
        precedence: num(item, "precedence"),
        rule_digest: await keep([str(item, "traffic"), str(item, "identity"), str(item, "device_posture")], keeping),
      },
    }, item);
    scan.link(account, "protected_by", rule, "gateway.rules");
  }
}

export async function readApiShield(scan: Scan, place: Place, zone: Ref): Promise<void> {
  const configuration = await scan.single("api_shield.config", place, { subject: zone, cell: true });
  if (configuration !== null) {
    const characteristics = list(configuration, "auth_id_characteristics").filter(isRecord);
    const shield = scan.add(place, "api_shield.config", scan.targetedCell("api_shield.config", place), {
      kind: "security_policy",
      id: `api-shield/${place.zone?.id ?? ""}`,
      label: "api shield configuration",
      // Header and claim names show how sessions are identified. Only their kinds are kept.
      attrs: {
        policy_type: "api_shield",
        auth_characteristics: characteristics.map((entry) => oneOf(str(entry, "type"), ["header", "cookie", "jwt"]) ?? "unknown").sort(compareText),
      },
    });
    scan.link(zone, "protected_by", shield, "api_shield.config");
  }
  const operations = await scan.enumerate({ operation: "api_shield.operations", place, idOf: (item) => str(item, "operation_id") });
  for (const item of operations.items) {
    const method = oneOf(str(item, "method"), ["GET", "POST", "HEAD", "OPTIONS", "PUT", "DELETE", "CONNECT", "PATCH", "TRACE"]);
    const operation = scan.add(place, "api_shield.operations", operations.cell, {
      kind: "security_policy",
      id: str(item, "operation_id") as string,
      label: `${method ?? "unknown"} operation`,
      attrs: { policy_type: "api_operation", method, endpoint: templateOf(str(item, "endpoint")) },
    }, item);
    scan.link(zone, "protected_by", operation, "api_shield.operations");
  }
}

/** Keep the shape of an endpoint template. A segment that is not a plain word is replaced, since it may be data. */
export function templateOf(endpoint: string | null): string | null {
  if (endpoint === null) return null;
  return endpoint
    .split("?", 1)[0]!
    .split("/")
    .map((segment) => (segment === "" || /^[a-z][a-z_-]{0,31}$/u.test(segment) || /^v\d{1,3}$/u.test(segment) || /^\{[a-z0-9_]{1,32}\}$/iu.test(segment) ? segment : "{masked}"))
    .join("/");
}
