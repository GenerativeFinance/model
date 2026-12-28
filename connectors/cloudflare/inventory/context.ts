/**
 * Inventory answers as records for a specialist's context. The repository side reads them from a file and never opens
 * the history itself. A resource appears by its label and the handle that the caller holds. One without a handle is
 * named by kind only, because it is not the caller's.
 */
import { canonicalJson, sha256 } from "./canonical.ts";
import type { Card } from "./card.ts";
import { evidenceRecord, type EvidenceSubject } from "./evidence.ts";
import type { History } from "./history.ts";
import type { ChangeAction } from "./impact.ts";
import type { Picture } from "./infrastructure.ts";
import type { Ref } from "./types.ts";

export const CONTEXT_RECORDS = "gefi.cloudflare.context-records.draft3";
export interface ContextRecord {
  readonly source_id: string;
  readonly role: "inventory";
  /** Whose record it is. A reader for another project must refuse it. */
  readonly project: string;
  readonly text: string;
  readonly sha256: string;
  readonly as_of: string;
  /** Too old after this. The reader compares it again, because a file can lie for days. */
  readonly valid_until: string | null;
  readonly data_class: "internal";
  readonly integration: "mock" | "integrated";
  readonly locator: { readonly evidence: string; readonly snapshot: string | null; readonly version: number | null };
}
export interface ContextRecords {
  readonly contract: typeof CONTEXT_RECORDS;
  readonly records: readonly ContextRecord[];
  /** Subjects for which nothing can be shown, and why. */
  readonly missing: readonly { readonly resource: string; readonly reasons: readonly string[] }[];
}

/** `subjects` are the handles that the host authorized for this caller. Nothing else gets a name. */
export function contextRecords(history: History, subjects: readonly EvidenceSubject[], at: string, options: { readonly action?: ChangeAction } = {}): ContextRecords {
  const handles = new Map(subjects.map((item) => [item.ref, item.handle]));
  const records: ContextRecord[] = [];
  const project = history.project;
  const missing: ContextRecords["missing"][number][] = [];
  for (const subject of subjects) {
    const evidence = evidenceRecord(history, subject, at);
    const picture = history.pictureAt(subject.ref, at, options);
    if (picture === null || evidence.observed_at === null || project === null) {
      missing.push({ resource: subject.handle, reasons: evidence.reasons });
      continue;
    }
    const text = canonicalJson({ resource: subject.handle, state: evidence.state, usable: evidence.reasons.length === 0, reasons: evidence.reasons, serving: evidence.serving, ...shown(picture, handles) });
    records.push({
      source_id: `inventory:${subject.handle}`, role: "inventory", project, text, sha256: sha256(text), as_of: `${evidence.observed_at.slice(0, 19)}Z`, valid_until: evidence.valid_until === null ? null : `${evidence.valid_until.slice(0, 19)}Z`, data_class: "internal",
      // A snapshot of files is no reading of the account either.
      integration: evidence.integration === "live" ? "integrated" : "mock",
      locator: { evidence: evidence.digest, snapshot: evidence.basis?.snapshot ?? null, version: evidence.basis?.version ?? null },
    });
  }
  return { contract: CONTEXT_RECORDS, records, missing };
}

function shown(picture: Picture, handles: ReadonlyMap<Ref, string>): Readonly<Record<string, unknown>> {
  const name = ({ ref, kind, label }: Card): unknown => (handles.has(ref) ? { kind, label, handle: handles.get(ref) } : { kind, not_assigned: true });
  const { entrances, needs, data, monitoring, impact, intent, open } = picture;
  return {
    entrances: entrances.map((item) => ({ from: name(item.resource), by: item.by, guards: item.guards.map(name) })),
    needs: needs.map((item) => ({ binding: item.binding, type: item.type, state: item.state, target: item.target === null ? null : name(item.target) })),
    data: data.map((item) => ({ place: name(item.resource), steps: item.depth })),
    monitoring: monitoring.map((item) => ({ of: name(item.resource), logs: item.logs, logpush: item.logpush })),
    impact: { action: impact.action, affected: impact.affected.map((item) => ({ resource: name(item.resource), effect: item.effect })) },
    declared: intent === null ? null : { status: intent.status, fields: intent.fields.map((item) => item.field) },
    not_known: open,
  };
}
