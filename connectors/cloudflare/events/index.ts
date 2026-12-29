import { SignalError, byText, digest, requireWindow, type Window } from "../metrics/basics.ts";
import { permits, type Grant, type Scope } from "../metrics/scope.ts";
import { normalizeEvent, type Category, type EventRecord } from "./normalize.ts";

export type StreamState = "available" | "denied" | "unavailable" | "expired";

export interface StreamInfo {
  readonly category: Category;
  readonly state: StreamState;
  /** 1 means complete. Null means that nobody knows whether rows were dropped. */
  readonly sampleInterval: number | null;
  readonly retentionMs: number;
  readonly region: string;
  /** Rows up to this time have arrived. */
  readonly completeTo: number | null;
}

export interface EventPort {
  /** Approved redacted exports only. The telemetry query needs a write role, so it is not reachable from here. */
  export(category: Category, window: Window): Promise<{ readonly info: StreamInfo; readonly rows: readonly unknown[] }>;
}

export interface StreamGap extends Window {
  readonly category: Category;
  readonly reason: "denied" | "unavailable" | "expired" | "not_yet_ingested" | "sampled" | "sampling_unknown" | "region_not_allowed" | "rows_rejected" | "rows_conflicted" | "row_limit" | "read_budget_exhausted";
  /** The next read that is permitted and could close the gap. Null when only a person can. */
  readonly next: string | null;
}

export interface Timeline {
  readonly window: Window;
  readonly entries: readonly EventRecord[];
  readonly gaps: readonly StreamGap[];
  readonly duplicates: number;
  readonly conflicts: readonly string[];
  readonly late: number;
  readonly digest: string;
}

const GRANT: Readonly<Record<Category, Grant>> = { log: "logs", trace: "logs", audit: "audit", security: "security", deployment: "deployments" };
export const CATEGORIES: readonly Category[] = ["log", "trace", "audit", "security", "deployment"];
const LATE = 5 * 60_000;
const MOST_ROWS = 5_000;

const order = (a: EventRecord, b: EventRecord): number =>
  a.eventTime - b.eventTime || (a.span ?? 0) - (b.span ?? 0) || byText(a.id, b.id) || byText(a.category, b.category) || byText(a.ref, b.ref);

/** Reads every permitted category for one project. A category that cannot be read is a gap in the result, not silence. */
export async function collectTimeline(scope: Scope, window: Window, port: EventPort, now: number, regions: ReadonlySet<string>, takeRead: () => boolean = () => true): Promise<Timeline> {
  requireWindow(window);
  if (scope.revoked) throw new SignalError("denied", "profile_revoked");
  const kept = new Map<string, EventRecord>();
  const conflicts = new Set<string>();
  const gaps: StreamGap[] = [];
  let duplicates = 0;
  for (const category of CATEGORIES) {
    const gap = (reason: StreamGap["reason"], next: string | null, part: Window = window): void => { gaps.push({ category, reason, next, ...part }); };
    // A resource without the grant is left out, and the gap says that its silence means nothing.
    const refused = [...scope.targets.keys()].filter((ref) => !permits(scope, ref, GRANT[category]));
    if (refused.length === scope.targets.size) { gap("denied", null); continue; }
    if (refused.length) gap("denied", null);
    if (!takeRead()) { gap("read_budget_exhausted", null); continue; }
    let answer;
    try {
      answer = await port.export(category, window);
    } catch {
      gap("unavailable", `retry_export:${category}`);
      continue;
    }
    const { info, rows } = answer;
    if (info.category !== category) throw new SignalError("internal", "stream_mismatch");
    if (!regions.has(info.region)) { gap("region_not_allowed", null); continue; }
    if (info.state !== "available") { gap(info.state, info.state === "unavailable" ? `retry_export:${category}` : null); continue; }
    const oldest = now - info.retentionMs;
    if (oldest > window.from) gap("expired", null, { from: window.from, to: Math.min(oldest, window.to) });
    if (info.completeTo === null || info.completeTo < window.to) gap("not_yet_ingested", `read_again:${category}`, { from: Math.min(window.to, Math.max(window.from, info.completeTo ?? window.from)), to: window.to });
    if (info.sampleInterval === null) gap("sampling_unknown", null);
    else if (info.sampleInterval > 1) gap("sampled", null);
    if (rows.length > MOST_ROWS) gap("row_limit", `read_shorter_window:${category}`);
    let rejected = 0;
    let conflicted = false;
    for (const raw of rows.slice(0, MOST_ROWS)) {
      if (raw !== null && typeof raw === "object" && "ref" in raw && typeof raw.ref === "string" && !permits(scope, raw.ref, GRANT[category])) continue;
      let event: EventRecord;
      try {
        event = normalizeEvent(scope.project, raw);
      } catch {
        rejected += 1;
        continue;
      }
      // A row about a resource outside the project is dropped before it can be counted or named.
      if (!permits(scope, event.ref, GRANT[category])) continue;
      if (event.category !== category) { rejected += 1; continue; }
      if (event.eventTime < Math.max(window.from, oldest) || event.eventTime >= window.to) continue;
      const key = `${category}:${event.ref}:${event.id}`;
      const known = kept.get(key);
      if (!known) kept.set(key, event);
      else if (digest({ ...known, observedTime: 0, skewed: false }) === digest({ ...event, observedTime: 0, skewed: false })) {
        duplicates += 1;
        if ((known.skewed && !event.skewed) || (known.skewed === event.skewed && event.observedTime < known.observedTime)) kept.set(key, event);
      } else {
        conflicts.add(key);
        conflicted = true;
      }
    }
    if (rejected) gap("rows_rejected", null);
    if (conflicted) gap("rows_conflicted", `retry_export:${category}`);
  }
  // Two copies that disagree prove nothing, so neither is used.
  for (const id of conflicts) kept.delete(id);
  const entries = [...kept.values()].sort(order);
  const conflictIds = [...new Set([...conflicts].map((key) => key.slice(key.lastIndexOf(":") + 1)))].sort();
  const body = { window, entries, gaps, duplicates, conflicts: conflictIds, late: entries.filter((e) => e.observedTime - e.eventTime > LATE).length };
  return { ...body, digest: digest(body) };
}

export function countBy(timeline: Timeline, keep: (event: EventRecord) => boolean): number {
  return timeline.entries.filter(keep).length;
}
