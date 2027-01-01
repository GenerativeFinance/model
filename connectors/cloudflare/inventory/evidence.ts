/**
 * What a plan, a release or a review can keep about one resource, and check again before it acts.
 *
 * The record names the resource by the caller's handle only. It says what was seen, when, in which version of the
 * history, and why it may not be used. It is no permission: a usable record means that the reading is good.
 */
import { digestOf } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import type { History } from "./history.ts";
import { resourceEvidence, type ServingDoubt } from "./serving.ts";
import { freeze } from "./snapshot.ts";
import { isRecord } from "./text.ts";
import type { Integration, Ref } from "./types.ts";

export const RESOURCE_EVIDENCE = "gefi.cloudflare.resource-evidence.draft1";

export interface EvidenceBody {
  readonly contract: typeof RESOURCE_EVIDENCE;
  /** The handle that the host gave the caller. */
  readonly resource: string;
  readonly kind: string;
  readonly environment: string;
  readonly integration: Integration | null;
  readonly asked_at: string;
  readonly state: "present" | "absent" | "unknown" | "not_recorded";
  /** Where in the history it was seen. Null when nothing is recorded. */
  readonly basis: { readonly version: number; readonly snapshot: string; readonly chain: string } | null;
  readonly observed_at: string | null;
  /** The reading is too old to act on after this. */
  readonly valid_until: string | null;
  readonly configuration: string | null;
  readonly revision: number | null;
  /** Null for a resource that runs no code. `versions` is empty when it is not known what serves. */
  readonly serving: { readonly versions: readonly { readonly number: number | null; readonly commit: string | null; readonly percentage: number }[]; readonly newest: number | null; readonly doubts: readonly ServingDoubt[] } | null;
  /** Empty exactly when the record can be used. */
  readonly reasons: readonly EvidenceReason[];
}
export type EvidenceReason = "absent" | "state_unknown" | "not_recorded" | "expired" | "serving_not_known" | "versions_not_fully_read";
export interface EvidenceRecord extends EvidenceBody {
  readonly digest: string;
}
type Source = Pick<History, "stateAt" | "revisionOf" | "versions" | "versionAt" | "servingEvidenceAt" | "maxAgeMs" | "integration" | "numberOf">;
export interface EvidenceSubject {
  readonly handle: string;
  readonly kind: string;
  readonly env: string;
  /** Stays with the host. */
  readonly ref: Ref;
}

export function evidenceRecord(history: Source, { handle, kind, env, ref }: EvidenceSubject, at: string): EvidenceRecord {
  if (handle === ref) throw new InventoryError("invalid", "the record needs the caller's handle, not the inventory ref");
  const seen = resourceEvidence(history, ref, at);
  const { serving } = seen;
  const reasons: EvidenceReason[] = seen.state === "present" ? [] : [seen.state === "unknown" ? "state_unknown" : seen.state];
  if (seen.expired) reasons.push("expired");
  if (serving?.doubts.includes("versions_not_fully_read") === true) reasons.push("versions_not_fully_read");
  else if (seen.state === "present" && !seen.usable && !seen.expired) reasons.push("serving_not_known");
  const body: EvidenceBody = {
    contract: RESOURCE_EVIDENCE, resource: handle, kind, environment: env, integration: history.integration, asked_at: at, state: seen.state,
    basis: seen.snapshot === null || seen.version === null || seen.chain === null || seen.state === "not_recorded" ? null : { version: seen.version, snapshot: seen.snapshot, chain: seen.chain },
    observed_at: seen.observedAt, valid_until: seen.observedAt === null ? null : new Date(Date.parse(seen.observedAt) + history.maxAgeMs).toISOString(),
    configuration: seen.configuration, revision: seen.revision,
    serving: serving === null ? null : { versions: serving.active.map(({ number, commit, percentage }) => ({ number, commit, percentage })), newest: serving.newest === null ? null : history.numberOf(serving.newest, at), doubts: serving.doubts },
    reasons,
  };
  return freeze({ ...body, digest: digestOf(body) });
}

export type EvidenceChange = EvidenceReason | "other_history" | "configuration_changed" | "serving_changed" | "appeared";
export interface Recheck {
  /** False when anything that the record rests on is different, or cannot be seen now. */
  readonly holds: boolean;
  readonly changes: readonly EvidenceChange[];
  /** The record as it would be written now. */
  readonly now: EvidenceRecord;
}

/** Ask again right before acting. A newer reading with the same content is no change. */
export function recheckEvidence(history: Source, record: unknown, subject: EvidenceSubject, at: string): Recheck {
  const before = parseEvidence(record);
  if (before.resource !== subject.handle || before.kind !== subject.kind || before.environment !== subject.env) throw new InventoryError("conflict", "the record is about another resource");
  if (Date.parse(at) < Date.parse(before.asked_at)) throw new InventoryError("invalid", "a record cannot be checked at a time before it was made");
  const now = evidenceRecord(history, subject, at);
  const changes = new Set<EvidenceChange>(now.reasons);
  // The same number with another chain: an older copy was restored, or something was erased since.
  if (before.basis !== null && history.versions[before.basis.version - 1]?.chain !== before.basis.chain) changes.add("other_history");
  if (before.state !== "present" && now.state === "present") changes.add("appeared");
  if (before.state === "present" && now.state === "present") {
    if (before.configuration !== now.configuration || before.revision !== now.revision) changes.add("configuration_changed");
    if (digestOf(before.serving?.versions ?? null) !== digestOf(now.serving?.versions ?? null)) changes.add("serving_changed");
  }
  return { holds: changes.size === 0 && before.reasons.length === 0, changes: [...changes].sort(), now };
}

export function parseEvidence(value: unknown): EvidenceRecord {
  if (!isRecord(value) || value["contract"] !== RESOURCE_EVIDENCE) throw new InventoryError("invalid", "this is not a resource evidence record");
  const { digest, ...body } = value;
  if (digest !== digestOf(body)) throw new InventoryError("conflict", "the record does not match its digest");
  return value as unknown as EvidenceRecord;
}
