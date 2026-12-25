/**
 * What each operation needs. A pair of operation and kind that is not in this table does not exist.
 *
 * Permission names are the candidates listed in model#60, read on 2026-12-24. They are not verified against a live
 * token. Session A's operation register replaces them. A name that is `unconfirmed` there is left out here, which
 * disables the operation.
 */
import type { Env } from "./shape.ts";

export const KINDS = [
  "account", "zone", "worker", "worker_route", "pages_project", "d1", "r2", "kv", "queue", "dns_record", "zone_setting",
  "ruleset", "access_app", "access_policy", "api_shield",
] as const; // prettier-ignore
export type Kind = (typeof KINDS)[number];

export const OPERATIONS = [
  "list", "inspect", "inspect_schema", "inspect_keys", "read_source", "read_events",
  "create", "update", "deploy", "rollback", "migrate", "rotate_secret", "retire",
] as const; // prettier-ignore
export type Operation = (typeof OPERATIONS)[number];

/** Each role has its own credential. No role can stand in for another. */
export const ROLES = ["reader", "dev_writer", "sensitive_writer", "destructive"] as const;
export type CredentialRole = (typeof ROLES)[number];

/** R metadata, S sensitive data, D change in dev, H change that needs a person, X deletion. Letters as in model#59. */
export type Risk = "R" | "S" | "D" | "H" | "X";

export interface Rule {
  readonly operation: Operation;
  readonly kind: Kind;
  readonly permission: string;
  readonly scope: "account" | "zone";
  /** Risk in dev. A change anywhere else is at least H. */
  readonly risk: Risk;
  readonly phase: 1 | 2 | 4;
}

const ZONE_KINDS: ReadonlySet<Kind> = new Set(["zone", "worker_route", "dns_record", "zone_setting", "ruleset", "api_shield"]);
export const isZoneKind = (kind: Kind): boolean => ZONE_KINDS.has(kind);

const READ: Partial<Record<Kind, string>> = {
  zone: "Zone Read",
  worker: "Workers Metadata Read-Only",
  worker_route: "Workers Routes Read",
  pages_project: "Pages Metadata Read",
  d1: "D1 Metadata Read",
  r2: "Workers R2 Storage Metadata Read",
  kv: "Workers KV Storage Metadata Read",
  queue: "Queues Metadata Read",
  dns_record: "DNS Read",
  zone_setting: "Zone Settings Read",
  ruleset: "Zone WAF Read",
  access_app: "Access: Apps Read",
  access_policy: "Access: Policies Read",
  api_shield: "Domain API Gateway Read",
};
const WRITE: Partial<Record<Kind, string>> = {
  worker: "Workers Scripts Write",
  worker_route: "Workers Routes Write",
  d1: "D1 Write",
  r2: "Workers R2 Storage Write",
  kv: "Workers KV Storage Write",
  queue: "Queues Write",
  dns_record: "DNS Write",
  zone_setting: "Zone Settings Write",
  ruleset: "Zone WAF Write",
  access_app: "Access: Apps Write",
  access_policy: "Access: Policies Write",
};

const rules = new Map<string, Rule>();
function add(operation: Operation, kind: Kind, permission: string | undefined, risk: Risk, phase: Rule["phase"]): void {
  if (permission === undefined) return;
  // Zones are listed for an account. Everything else about them belongs to the zone.
  const scope = isZoneKind(kind) && !(operation === "list" && kind === "zone") ? "zone" : "account";
  rules.set(`${operation}:${kind}`, Object.freeze({ operation, kind, permission, scope, risk, phase }));
}

for (const kind of KINDS) {
  add("list", kind, kind === "zone" ? "Zone Zone Read" : READ[kind], "R", 1); // The provider has two names for zones.
  add("inspect", kind, READ[kind], "R", 1);
}
add("inspect_schema", "d1", "D1 Read", "S", 1);
add("inspect_keys", "kv", "Workers KV Storage Read", "S", 1);
add("read_source", "worker", "Individual Workers Content Read-Only", "S", 1);
add("create", "r2", WRITE.r2, "D", 2);
add("create", "worker", WRITE.worker, "D", 2);
add("deploy", "worker", WRITE.worker, "D", 2);
add("update", "worker", WRITE.worker, "D", 2);
add("update", "queue", WRITE.queue, "D", 2);
add("update", "kv", WRITE.kv, "D", 2);
add("rollback", "worker", WRITE.worker, "H", 2);
add("migrate", "d1", WRITE.d1, "H", 2);
add("rotate_secret", "worker", WRITE.worker, "H", 2);
for (const kind of ["worker_route", "dns_record", "zone_setting", "ruleset", "access_app", "access_policy"] as const)
  add("update", kind, WRITE[kind], "H", 2); // Exposure and access policy need a person in every environment.
for (const kind of ["dns_record", "worker_route", "worker", "d1", "r2", "kv", "queue"] as const)
  add("retire", kind, WRITE[kind], "X", 4);

export const RULES: ReadonlyMap<string, Rule> = rules;

export function riskIn(rule: Rule, env: Env): Risk {
  return rule.risk === "D" && env !== "dev" ? "H" : rule.risk;
}

/** Changes outside dev belong to supervised production, whatever the phase of the rule itself. */
export function phaseIn(rule: Rule, env: Env): number {
  return isChange(rule) && env !== "dev" ? 4 : rule.phase;
}

export const isChange = (rule: Rule): boolean => rule.risk !== "R" && rule.risk !== "S";

export function roleFor(rule: Rule, env: Env): CredentialRole {
  return ({ R: "reader", S: "reader", D: "dev_writer", H: "sensitive_writer", X: "destructive" } as const)[riskIn(rule, env)];
}

/** Everything a role may ever hold. A credential with more is refused, not trimmed. */
export function ceiling(role: CredentialRole, env: Env): ReadonlySet<string> {
  return new Set([...rules.values()].filter((r) => roleFor(r, env) === role).map((r) => r.permission));
}
