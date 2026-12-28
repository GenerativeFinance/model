/**
 * Whether a bucket can be read from the internet, under which names, and from which web pages (#67, #122). No object, key
 * or credential is read. The three operations are recorded in `registry/proposals.ts` and not reviewed yet, so nothing
 * here runs until the host confirms each of them.
 */
import type { Place, Scan } from "../../inventory/scan.ts";
import { bool, isRecord, list, oneOf, str } from "../../inventory/text.ts";
import type { Ref } from "../../inventory/types.ts";

const METHODS = ["GET", "PUT", "POST", "DELETE", "HEAD"] as const;
const READS = ["r2.managed_domain", "r2.custom_domains", "r2.cors"] as const;

export async function readExposure(scan: Scan, place: Place, bucket: Ref, name: string, jurisdiction: string | null): Promise<void> {
  const open = READS.filter((id) => scan.confirmed(id, place));
  if (open.length === 0) return;
  // The connector sends no jurisdiction, so the answer could be about another bucket of the same name.
  if (jurisdiction !== null && jurisdiction !== "default") {
    for (const id of open) scan.gap("unsupported", "r2_bucket", place, id, bucket);
    return;
  }
  const path = { bucket_name: name };
  if (open.includes("r2.managed_domain")) {
    const item = await scan.single("r2.managed_domain", place, { path, subject: bucket });
    const enabled = item === null ? null : bool(item, "enabled");
    if (enabled !== null) scan.builder.extend(bucket, { attrs: { public_address: enabled } });
    else if (item !== null) scan.gap("malformed", "r2_bucket", place, "r2.managed_domain", bucket);
  }
  if (open.includes("r2.custom_domains")) await readDomains(scan, place, bucket, path);
  if (open.includes("r2.cors")) {
    const item = await scan.single("r2.cors", place, { path, subject: bucket });
    const rules = item === null ? null : corsOf(item);
    if (rules !== null) scan.builder.extend(bucket, { attrs: { cors: rules } });
    else if (item !== null) scan.gap("malformed", "r2_bucket", place, "r2.cors", bucket);
  }
}

async function readDomains(scan: Scan, place: Place, bucket: Ref, path: Readonly<Record<string, string>>): Promise<void> {
  const domains = await scan.enumerate({
    operation: "r2.custom_domains", place, parent: bucket, path, itemsIn: "domains",
    idOf: (item) => (bool(item, "enabled") === null ? null : str(item, "domain")),
  });
  // The names may belong to a zone outside the grant. That the bucket is public under some name is its own property.
  if (domains.state === "complete") scan.builder.extend(bucket, { attrs: { public_domains: domains.items.filter((item) => bool(item, "enabled") === true).length } });
  const zones = new Map(place.account.zones.map((zone) => [zone.id, zone]));
  for (const item of domains.items) {
    const hostname = str(item, "domain") as string;
    const zone = zones.get(str(item, "zoneId") ?? "");
    if (zone === undefined) {
      if (str(item, "zoneId") === null) scan.gap("link_missing", "domain", place, "r2.custom_domains", bucket);
      else scan.withhold();
      continue;
    }
    const ref = scan.add({ ...place, zone }, "r2.custom_domains", domains.cell, {
      kind: "domain", id: `r2/${path["bucket_name"]}/${hostname}`, label: hostname,
      attrs: { hostname, source: "r2", enabled: bool(item, "enabled"), min_tls: oneOf(str(item, "minTLS"), ["1.0", "1.1", "1.2", "1.3"]) },
    }, item);
    scan.link(ref, "hosts", bucket, "r2.custom_domains");
  }
}

/** One entry for each rule: who may, and with which methods. Origins are other people's sites, so they are not named. */
function corsOf(item: Record<string, unknown>): readonly string[] | null {
  if (!Array.isArray(item["rules"])) return null;
  const out: string[] = [];
  for (const rule of item["rules"]) {
    const allowed = isRecord(rule) ? rule["allowed"] : null;
    if (!isRecord(allowed)) return null;
    const [origins, methods] = [list(allowed, "origins"), list(allowed, "methods")];
    if (origins.length === 0 || methods.length === 0 || !origins.every((origin) => typeof origin === "string") || !methods.every((method) => (METHODS as readonly unknown[]).includes(method))) return null;
    const who = origins.includes("*") ? "any" : origins.some((origin) => (origin as string).includes("*")) ? "pattern" : "listed";
    out.push(`${who}: ${METHODS.filter((method) => methods.includes(method)).join(" ")}`);
  }
  return out;
}
