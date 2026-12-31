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
// A known identifier can also occur inside a longer token. The lookahead finds overlapping candidates.
const EMBEDDED_ID = /(?=([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}))/gi;
const WHOLE_ID = /^(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$(?![\s\S])/i;
interface Identifiers {
  readonly exact: ReadonlySet<string>;
  readonly compound: readonly string[];
}
const idsOf = new WeakMap<HostContext, Identifiers>();

/** Names such as a script name are labels as well, so only identifiers that look like one are collected. */
function identifiers(context: HostContext): Identifiers {
  const cached = idsOf.get(context);
  if (cached) return cached;
  const exact = new Set<string>();
  const compound = new Set<string>();
  for (const resource of context.resources) {
    for (const id of [resource.accountId, resource.zoneId, resource.nativeId, ...Object.values(resource.otherIds ?? {})]) {
      if (id !== null && PROVIDER_ID.test(id)) (WHOLE_ID.test(id) ? exact : compound).add(id);
    }
  }
  const ids = { exact, compound: [...compound] };
  idsOf.set(context, ids);
  return ids;
}

function holdsIdentifier(value: string, context: HostContext): boolean {
  if (!MAY_HOLD_ID.test(value)) return false;
  if (PROVIDER_ID.test(value)) return true;
  const { exact, compound } = identifiers(context);
  for (const [, candidate] of value.matchAll(EMBEDDED_ID)) if (exact.has(candidate!)) return true;
  return compound.some((id) => value.includes(id));
}

export function assertSafe(data: Json, context: HostContext): void {
  const visit = (value: Json): void => {
    if (typeof value === "string") {
      if (holdsIdentifier(value, context) || SECRETS.test(value)) throw new ConnectorError("output_unsafe");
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
