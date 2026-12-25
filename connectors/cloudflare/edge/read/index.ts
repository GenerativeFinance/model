/**
 * Zones, DNS, TLS, rulesets, Access, Gateway and API Shield (#69). Run it after the workers adapter: hostnames are joined
 * to records and Access apps only when they are already in the graph.
 */
import type { Keeping } from "../../inventory/ports.ts";
import type { Place, Scan } from "../../inventory/scan.ts";
import { bool, num, oneOf, rec, str } from "../../inventory/text.ts";
import { readAccess, readApiShield, readGateway, servedHosts } from "./access.ts";
import { classifyContent, delegationOf, digestContent, RECORD_TYPES } from "./dns.ts";
import { readRulesets } from "./rulesets.ts";

export { classifyContent } from "./dns.ts";
export { effectivePolicy, type EffectivePolicy } from "./effective.ts";
export { KNOWN_PHASES, ORDERED_PHASES } from "./rulesets.ts";

/**
 * `contentKey` keys the digests of record contents and rules, so that equal digests show equality but cannot be guessed
 * from a word list. `artifacts` receives the rule definitions, which hold paths, people and addresses.
 */
export type EdgeReadOptions = Keeping;

/** TLS settings approved for reading. Each is a separate targeted call. */
export const TLS_SETTINGS = ["ssl", "min_tls_version", "tls_1_3", "always_use_https", "automatic_https_rewrites", "opportunistic_encryption"] as const;
const SETTING_VALUES = ["on", "off", "zrt", "flexible", "full", "strict", "origin_pull", "1.0", "1.1", "1.2", "1.3"] as const;

export function edgeAdapter(options: EdgeReadOptions): (scan: Scan) => Promise<void> {
  return async (scan) => {
    for (const account of scan.scope.accounts) {
      const place: Place = { account };
      const accountRef = await readAccount(scan, place);
      await readRegistrar(scan, place);
      for (const zone of account.zones) {
        const inZone = { account, zone };
        const zoneRef = await readZone(scan, inZone);
        if (zoneRef === null) continue;
        if (accountRef !== null) scan.link(accountRef, "owns", zoneRef, "zones.get");
        await readTls(scan, inZone, zoneRef);
        await readDns(scan, inZone, zoneRef, options);
        await readRulesets(scan, inZone, zoneRef, options);
        await readApiShield(scan, inZone, zoneRef);
      }
      if (accountRef !== null) {
        await readRulesets(scan, place, accountRef, options);
        await readAccess(scan, place, accountRef, options);
        await readGateway(scan, place, accountRef, options);
      }
    }
  };
}

async function readAccount(scan: Scan, place: Place): Promise<string | null> {
  const item = await scan.single("accounts.get", place, { cell: true });
  if (item === null) return null;
  if (str(item, "id") !== place.account.id) {
    scan.gap("ownership_mismatch", "account", place, "accounts.get");
    scan.targetedCell("accounts.get", place, "failed");
    return null;
  }
  // The alias is the label. The account's real name can identify a person or a customer.
  return scan.add(place, "accounts.get", scan.targetedCell("accounts.get", place), {
    kind: "account",
    id: place.account.id,
    label: place.account.alias,
    attrs: { type: oneOf(str(item, "type"), ["standard", "enterprise"]), enforce_two_factor: bool(rec(item, "settings"), "enforce_twofactor") },
  }, item);
}

async function readZone(scan: Scan, place: Place & { zone: NonNullable<Place["zone"]> }): Promise<string | null> {
  const item = await scan.single("zones.get", place, { cell: true });
  if (item === null) return null;
  // A zone can move to another account while the grant still names it. Reading on would cross that boundary.
  if (str(item, "id") !== place.zone.id || str(rec(item, "account"), "id") !== place.account.id) {
    scan.gap("ownership_mismatch", "zone", place, "zones.get");
    scan.targetedCell("zones.get", place, "failed");
    return null;
  }
  return scan.add(place, "zones.get", scan.targetedCell("zones.get", place), {
    kind: "zone",
    id: place.zone.id,
    label: str(item, "name") ?? place.zone.alias,
    attrs: {
      status: oneOf(str(item, "status"), ["initializing", "pending", "active", "moved"]),
      type: oneOf(str(item, "type"), ["full", "partial", "secondary", "internal"]),
      paused: bool(item, "paused"),
      plan: str(rec(item, "plan"), "legacy_id"),
    },
  }, item);
}

async function readTls(scan: Scan, place: Place, zone: string): Promise<void> {
  const settings: string[] = [];
  let complete = true;
  for (const setting of TLS_SETTINGS) {
    const item = await scan.single("zone_settings.get", place, { path: { setting_id: setting }, subject: zone });
    const value = item === null ? null : oneOf(str(item, "value"), SETTING_VALUES);
    if (value === null || value === "other") {
      if (item !== null) scan.gap("malformed", "zone", place, "zone_settings.get", zone);
      complete = false;
    } else settings.push(`${setting}=${value}`);
  }
  // A half-read list would look like a change, so it is all or nothing. The gaps say what failed.
  if (complete) scan.builder.extend(zone, { attrs: { tls_settings: settings } });
}

async function readDns(scan: Scan, place: Place & { zone: NonNullable<Place["zone"]> }, zone: string, options: EdgeReadOptions): Promise<void> {
  const records = await scan.enumerate({
    operation: "dns.list",
    place,
    idOf: (item) => (str(item, "name") !== null && str(item, "type") !== null ? str(item, "id") : null),
  });
  const addressed: { ref: string; name: string }[] = [];
  const zoneName = scan.builder.node(zone)?.label ?? "";
  for (const item of records.items) {
    const name = str(item, "name") as string;
    const type = oneOf(str(item, "type"), RECORD_TYPES) as NonNullable<ReturnType<typeof oneOf<(typeof RECORD_TYPES)[number]>>>;
    const content = str(item, "content");
    const ref = scan.add(place, "dns.list", records.cell, {
      kind: "dns_record",
      id: str(item, "id") as string,
      label: name,
      attrs: {
        type,
        proxied: bool(item, "proxied"),
        ttl: num(item, "ttl"),
        content_class: content === null ? null : classifyContent(type, content),
        content_digest: content === null ? null : digestContent(content, options.contentKey),
        delegation: delegationOf(type, name, zoneName),
      },
    }, item);
    if (type === "A" || type === "AAAA" || type === "CNAME") addressed.push({ ref, name });
  }
  resolveHosts(scan, place, addressed);
}

/** Joins hostnames to the record of exactly that name. A wildcard could cover them too, but which one wins is not stated. */
function resolveHosts(scan: Scan, place: Place, records: readonly { readonly ref: string; readonly name: string }[]): void {
  const { alias } = place.account;
  const routes = new Map<string, string[]>();
  for (const ref of scan.builder.ofKind("route", alias, place.zone?.alias ?? null)) {
    const host = routeHost(scan.builder.node(ref)?.label ?? "");
    if (host !== null) routes.set(host, [...(routes.get(host) ?? []), ref]);
  }
  for (const { ref, name } of records) {
    const domains = servedHosts(scan, alias, name);
    for (const host of [...domains, ...(routes.get(name) ?? [])]) scan.builder.addEdge(host, "resolved_by", ref, scan.derived("dns_exact_host"));
  }
}

function routeHost(pattern: string): string | null {
  const host = pattern.replace(/^https?:\/\//u, "").split("/", 1)[0] as string;
  return host.includes("*") ? null : host;
}

async function readRegistrar(scan: Scan, place: Place): Promise<void> {
  const names = await scan.enumerate({
    operation: "registrar.list",
    place,
    idOf: (item) => str(item, "domain_name") ?? str(item, "name") ?? str(item, "id"),
  });
  for (const item of names.items) {
    const name = (str(item, "domain_name") ?? str(item, "name") ?? str(item, "id")) as string;
    // Registrant contacts sit in the same record. The closed attribute list keeps them out.
    scan.add(place, "registrar.list", names.cell, {
      kind: "domain",
      id: `registrar/${name}`,
      label: name,
      attrs: {
        hostname: name,
        source: "registrar",
        registrar_status: oneOf(str(item, "status"), ["active", "pending", "expired", "registration_pending", "redemption_period"]),
        auto_renew: bool(item, "auto_renew"),
        locked: bool(item, "locked"),
      },
      facts: { expires_at: str(item, "expires_at") },
    }, item);
  }
}
