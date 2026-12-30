/**
 * Everything that stands in the way of an authorized read-only canary, found before the first request. It opens no
 * connection, asks for no credential and repeats no identifier. It permits nothing: `RemoteReads` checks every request
 * again, and a canary that is ready here can still be refused by the provider.
 */
import { digest } from "../contracts/v1/canonical.ts";
import type { Json } from "../contracts/v1/canonical.ts";
import type { Clock, Ports } from "../contracts/v1/ports.ts";
import { OPERATIONS, REGISTRY_DIGEST } from "../registry/registry.ts";
import { systemClock } from "./clock.ts";
import type { ConnectorConfig } from "./invoke.ts";
import { CanaryConfig, RemoteReads } from "./remote.ts";
import type { CanaryEvidence } from "./remote.ts";

export type PreflightCode =
  | "config_invalid" | "operation_not_eligible" | "canary_off" | "authorization_missing" | "account_missing" | "not_started" | "expired" | "ends_soon"
  | "zone_missing" | "zone_unused" | "requests_too_few" | "no_credential_check" | "operation_quarantined" | "port_missing"
  | "transport_not_connected" | "config_differs" | "network_is_mock" | "ledger_missing" | "ledger_not_durable" | "ledger_refuses"
  | "stopped" | "operation_forbidden" | "budget_spent";
export interface PreflightFinding {
  readonly code: PreflightCode;
  /** A blocker makes every call, or the named operation, end in a refusal. */
  readonly blocks: boolean;
  /** The field, port or operation. Never a value from the configuration other than the name of an operation. */
  readonly at: string;
  readonly fix: string;
}
export interface Preflight {
  readonly contract: "gefi.cloudflare.canary-preflight.v1";
  readonly ready: boolean;
  /** Always false: this function has no way to reach the network. */
  readonly sent: false;
  readonly config_digest: string | null;
  readonly registry: string;
  readonly minutes_left: number | null;
  /** Requests that no client of this authorization has reserved yet. Null when that is not known. */
  readonly requests_left: number | null;
  /** What could be sent now, and what could not. */
  readonly operations: { readonly allowed: readonly string[]; readonly excluded: readonly string[] };
  readonly findings: readonly PreflightFinding[];
}

const PORTS = ["policy", "journal", "redactor", "budget", "credentials"] as const satisfies readonly (keyof Ports)[];
const LEDGER: ReadonlySet<string> = new Set(["approval_required", "approval_mismatch", "dependency_failed"]);
const SOON_MS = 5 * 60_000;
const needsZone = (id: string): boolean => {
  const operation = OPERATIONS.get(id);
  return operation !== undefined && (operation.path.includes("{zone_id}") || id.startsWith("graphql.zones."));
};

export function preflight(raw: unknown, connector: ConnectorConfig = {}, ports: Ports = {}, clock: Clock = systemClock): Preflight {
  const findings: PreflightFinding[] = [];
  const add = (code: PreflightCode, at: string, fix: string, blocks = true) => void findings.push({ code, blocks, at, fix });
  const parsed = CanaryConfig.safeParse(raw);
  const config = parsed.success ? parsed.data : null;
  const now = clock.now();
  if (!parsed.success) {
    for (const { path } of parsed.error.issues) {
      const [field, index] = path;
      const eligible = field === "operations" && typeof index === "number";
      // The value may be anything that somebody pasted there, so only its place is named.
      add(eligible ? "operation_not_eligible" : "config_invalid", path.map(String).join(".").slice(0, 100) || "(whole document)",
        eligible ? "Name only reads that the compatibility table marks with \"Canary\"." : "Compare the field with `architecture/canary.template.json` and the schema in the catalogue.");
    }
  }
  if (config) {
    const { authorization, operations, zone_ids: zones, limits } = config;
    if (!config.enabled) add("canary_off", "enabled", "A person sets this to true together with the authorization.");
    if (!authorization) add("authorization_missing", "authorization", "A person who may decide about the account fills this in.");
    if (!config.account_id) add("account_missing", "account_id", "Name the one account that the authorization covers.");
    if (authorization) {
      const [from, to] = [Date.parse(authorization.starts_at), Date.parse(authorization.expires_at)];
      if (now < from) add("not_started", "authorization.starts_at", "Wait, or ask for another time.");
      else if (now >= to) add("expired", "authorization.expires_at", "Ask for a new authorization. An old one is never extended.");
      else if (to - now < SOON_MS) add("ends_soon", "authorization.expires_at", "Less than five minutes are left.", false);
    }
    const zoned = operations.filter(needsZone);
    if (zones.length === 0) for (const id of zoned) add("zone_missing", id, "Name the zone in `zone_ids`, or leave the operation out.");
    else if (zoned.length === 0) add("zone_unused", "zone_ids", "No listed operation reads a zone. Leave the zones out.", false);
    if (limits.requests < operations.length) add("requests_too_few", "limits.requests", `${operations.length} operations need at least as many requests.`, false);
    if (!operations.includes("accounts.tokens.verify")) add("no_credential_check", "operations", "List `accounts.tokens.verify` first, so that a wrong credential shows in one request.", false);
    for (const id of operations) if (connector.quarantined?.has(id)) add("operation_quarantined", id, "The published schema changed. It needs a new review.");
  }
  for (const name of PORTS) if (!ports[name]) add("port_missing", `ports.${name}`, "The host has to provide it.");
  const { remote } = connector;
  let observed: CanaryEvidence | null = null;
  if (!(remote instanceof RemoteReads) || ports.transport !== remote) {
    add("transport_not_connected", "ports.transport", "Give the same `RemoteReads` to the connector as `remote` and to the call as `transport`.");
  } else {
    if (config && digest(remote.config as unknown as Json) !== digest(config as unknown as Json)) add("config_differs", "remote", "The transport was built from another configuration than this one.");
    if (remote.integration === "mock") add("network_is_mock", "network", "Nothing leaves the machine. Right for a rehearsal, and no evidence about Cloudflare.", false);
    observed = remote.evidence;
    const { stopped, requests } = observed;
    if (!remote.durable) {
      if (remote.integration === "mock") add("ledger_not_durable", "ledger", "The count ends with this client. Right for a rehearsal.", false);
      else add("ledger_missing", "ledger", "Give `RemoteReads` a ledger that outlives the process, such as `SqliteCanaryLedger`.");
    }
    if (stopped && LEDGER.has(stopped)) add("ledger_refuses", "ledger", `The ledger says \`${stopped}\`. Open it for exactly this configuration after the approval was checked.`);
    else if (stopped) add("stopped", "remote", `The canary ended with \`${stopped}\`. Find the cause before a new one.`);
    else if (requests.length >= remote.config.limits.requests) add("budget_spent", "limits.requests", "Every allowed request was used.");
    else for (const id of remote.config.operations) if (remote.refusal(id) === "provider_forbidden") add("operation_forbidden", id, "The credential lacks the permission. It is not tried again.");
  }
  const connected = remote instanceof RemoteReads && !findings.some((each) => each.code === "config_differs" || each.code === "ledger_refuses") ? remote : null;
  const known = connected && observed && (connected.durable || connected.integration === "mock") ? observed : null;
  const blocked = new Set(findings.filter((each) => each.blocks).map((each) => each.at));
  const listed = config?.operations ?? [];
  // A blocker that names no operation holds for all of them.
  const allowed = [...blocked].some((at) => !listed.includes(at)) ? [] : listed.filter((id) => !blocked.has(id) && connected?.refusal(id) === null);
  return {
    contract: "gefi.cloudflare.canary-preflight.v1", ready: findings.every((each) => !each.blocks), sent: false,
    config_digest: config && digest(config as unknown as Json), registry: REGISTRY_DIGEST,
    minutes_left: config?.authorization ? Math.max(0, Math.floor((Date.parse(config.authorization.expires_at) - now) / 60_000)) : null,
    requests_left: known ? Math.max(0, known.request_limit - known.requests.length) : null,
    operations: { allowed, excluded: listed.filter((id) => !allowed.includes(id)) }, findings,
  };
}
