/** The last check before a result leaves: no secret, no provider identifier, no unsafe text. It fails closed. */
import type { Json } from "../contracts/v1/canonical.ts";
import type { HostContext } from "../contracts/v1/context.ts";
import { ConnectorError } from "../contracts/v1/errors.ts";

const SECRETS =
  /-----BEGIN [A-Z ]*PRIVATE KEY-----|\bbearer\s+[A-Za-z0-9._~+/-]{16,}|\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}|\bcf(?:ut|at|k|oat|ort)_[A-Za-z0-9_-]{20,}|\bv1\.0-[0-9a-f]{20,}|\/\/[^\s/:@]+:[^\s/@]+@/i;
/** The shapes of Cloudflare's own identifiers. Digests have 64 digits and do not match. */
const PROVIDER_ID = /(?<![0-9a-f])(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?![0-9a-f])/i;

/** Any identifier has a run like this, so most text needs no further look. */
const MAY_HOLD_ID = /[0-9a-f]{8}-?[0-9a-f]{4}/i;
const idsOf = new WeakMap<HostContext, readonly string[]>();

/** Names such as a script name are labels as well, so only identifiers that look like one are collected. */
function identifiers(context: HostContext): readonly string[] {
  let ids = idsOf.get(context);
  if (!ids) {
    const all = context.resources.flatMap((r) => [r.accountId, r.zoneId, r.nativeId, ...Object.values(r.otherIds ?? {})]);
    ids = [...new Set(all.filter((id): id is string => id !== null && PROVIDER_ID.test(id)))];
    idsOf.set(context, ids);
  }
  return ids;
}

export function assertSafe(data: Json, context: HostContext): void {
  const visit = (value: Json): void => {
    if (typeof value === "string") {
      const id = MAY_HOLD_ID.test(value) && (PROVIDER_ID.test(value) || identifiers(context).some((each) => value.includes(each)));
      if (id || SECRETS.test(value)) throw new ConnectorError("output_unsafe");
    } else if (Array.isArray(value)) value.forEach(visit);
    else if (typeof value === "object" && value !== null) {
      for (const [key, item] of Object.entries(value)) {
        visit(key);
        visit(item);
      }
    }
  };
  visit(data);
}
