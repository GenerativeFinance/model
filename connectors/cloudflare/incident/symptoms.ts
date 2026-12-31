import { DAY, HOUR, MINUTE, byText, digest } from "../metrics/basics.ts";
import { pairedCountsProblem, shareInterval, type Check } from "../metrics/health.ts";
import { effectiveCount } from "../metrics/query.ts";
import type { ServiceFacts, Snapshot } from "./observe.ts";

export type SymptomKind =
  | "errors" | "unavailable" | "latency" | "backlog" | "binding" | "release_mismatch" | "not_ready" | "usage_spike" | "security_spike" | "telemetry_gap";

export interface Symptom {
  readonly ref: string;
  readonly kind: SymptomKind;
  /** Start of the first affected bucket. Null when it cannot be dated. */
  readonly onset: number | null;
  readonly check: string;
  readonly digest: string;
}

/** An alert from outside. It is a claim to test, not a finding. */
export interface Alert {
  readonly id: string;
  readonly ref: string;
  readonly kind: SymptomKind;
  readonly at: number;
}

const LONGEST_HOLE = 1;

/** Start of the bad stretch that reaches the end of the data. One good or missing bucket does not end it. */
export function onsetOf(facts: ServiceFacts): number | null {
  const { requests, errors, spec } = facts;
  if (!requests || !errors || spec.kind !== "worker" || requests.state === "unavailable" || errors.state === "unavailable" || pairedCountsProblem(requests, errors)) return null;
  const allowed = 10_000 - spec.policy.availability.targetBps;
  const asked = new Map<number, number>(), rows = new Map<number, { value: number; interval: number }[]>(), failed = new Map<number, number>();
  for (const p of requests.points) {
    asked.set(p.from, (asked.get(p.from) ?? 0) + (p.value ?? 0));
    rows.set(p.from, [...(rows.get(p.from) ?? []), { value: p.value ?? 0, interval: p.sampleInterval ?? 1 }]);
  }
  for (const p of errors.points) failed.set(p.from, (failed.get(p.from) ?? 0) + (p.value ?? 0));
  let onset: number | null = null, hole = 0;
  for (let at = requests.window.to - requests.bucketMs; at >= requests.window.from; at -= requests.bucketMs) {
    const all = asked.get(at) ?? 0;
    const share = all === 0 ? 0 : (failed.get(at) ?? 0) / all;
    const counted = effectiveCount(rows.get(at) ?? []);
    const bad = all > 0 && shareInterval(share * counted, counted).low > allowed;
    if (bad) { onset = at; hole = 0; } else if ((hole += 1) > LONGEST_HOLE) { if (onset !== null || hole > 6) break; }
  }
  return onset;
}

const KIND: Partial<Record<string, SymptomKind>> = {
  availability: "errors", http_status: "errors", error_budget: "errors", latency: "latency", queue: "backlog", bindings: "binding", release: "release_mismatch", probe: "not_ready",
};

const SECURITY_WINDOW = 30 * MINUTE;

export function securityWindow(snapshot: Snapshot): { from: number; middle: number; to: number } | null {
  const { timeline } = snapshot;
  const to = snapshot.window.to, middle = to - SECURITY_WINDOW, from = middle - SECURITY_WINDOW;
  if (to > snapshot.at || timeline.window.to < to || timeline.window.from > from ||
    timeline.gaps.some((g) => g.category === "security" && g.from < to && g.to > from) ||
    timeline.entries.some((e) => e.category === "security" && e.skewed && e.eventTime >= from && e.eventTime < to && snapshot.services.has(e.ref))) return null;
  return { from, middle, to };
}

/** Proposed shadow rule. A count comparison requires complete, unsampled redacted exports for both windows. */
function securityCounts(snapshot: Snapshot): Map<string, { recent: number; baseline: number; onset: number }> {
  const window = securityWindow(snapshot);
  const counts = new Map<string, { recent: number; baseline: number; onset: number }>();
  if (!window) return counts;
  const { from, middle, to } = window;
  const ids = new Set<string>();
  for (const event of snapshot.timeline.entries) {
    if (event.category !== "security" || event.eventTime < from || event.eventTime >= to || !snapshot.services.has(event.ref)) continue;
    if (event.code !== "blocked" && event.code !== "challenged") continue;
    const key = `${event.ref}|${event.id}`;
    if (ids.has(key)) continue;
    ids.add(key);
    const total = counts.get(event.ref) ?? { recent: 0, baseline: 0, onset: to };
    if (event.eventTime >= middle) {
      total.recent += 1;
      total.onset = Math.min(total.onset, event.eventTime);
    } else total.baseline += 1;
    counts.set(event.ref, total);
  }
  return counts;
}

export function symptoms(snapshot: Snapshot): Symptom[] {
  const out: Symptom[] = [];
  const security = securityCounts(snapshot);
  for (const [ref, facts] of [...snapshot.services].sort(([a], [b]) => byText(a, b))) {
    const add = (kind: SymptomKind, onset: number | null, check: Check | { name: string; evidence?: object }): void => {
      if (!out.some((s) => s.ref === ref && s.kind === kind)) out.push({ ref, kind, onset, check: check.name, digest: digest({ ref, kind, check }) });
    };
    const errorsFrom = onsetOf(facts);
    for (const check of facts.verdict.checks) {
      if (check.result === "ok" || check.name.startsWith("dependency:")) continue;
      if (check.result === "unknown") {
        // Only the loss of the main signal is a symptom. Other gaps are listed as missing evidence.
        if ((check.name === "freshness" || check.name === "availability") && (check.reason === "telemetry_late" || check.reason === "signal_unavailable" || check.reason === "coverage_too_low")) add("telemetry_gap", null, check);
        continue;
      }
      // Used-up budget alone is about the past: without current errors it is not a new incident.
      if (check.name === "error_budget" && errorsFrom === null) continue;
      if (check.name === "probe" && facts.spec.kind === "external") { add("unavailable", null, check); continue; }
      const kind = KIND[check.name];
      if (!kind) continue;
      const queue = facts.queue && "oldestAgeMs" in facts.queue ? facts.queue : null;
      add(kind, kind === "errors" ? errorsFrom : kind === "backlog" && queue?.oldestAgeMs != null ? snapshot.at - queue.oldestAgeMs : null, check);
    }
    const spike = facts.usageAnomalies?.found.at(-1);
    if (spike) add("usage_spike", spike.from, { name: "usage" });
    const activity = security.get(ref);
    if (activity && activity.recent >= 20 && activity.recent - activity.baseline >= 15 && activity.recent >= 3 * activity.baseline) {
      add("security_spike", activity.onset, { name: "security_events", evidence: activity });
    }
  }
  return out;
}

/** Same resource and kind within the cooldown are one alert. */
export function suppress(alerts: readonly Alert[], cooldown = HOUR): { readonly kept: readonly Alert[]; readonly suppressed: number } {
  const last = new Map<string, number>();
  const kept: Alert[] = [];
  for (const alert of [...alerts].sort((a, b) => a.at - b.at || byText(a.id, b.id))) {
    const key = `${alert.ref}|${alert.kind}`;
    const before = last.get(key);
    // Each repeat extends the silence, but never beyond one day.
    if (before !== undefined && alert.at - before < cooldown && alert.at - (kept.findLast((a) => `${a.ref}|${a.kind}` === key)?.at ?? 0) < DAY) { last.set(key, alert.at); continue; }
    last.set(key, alert.at);
    kept.push(alert);
  }
  return { kept, suppressed: alerts.length - kept.length };
}

export interface Group {
  readonly refs: readonly string[];
  readonly symptoms: readonly Symptom[];
}

const TOGETHER = 20 * MINUTE;

/** Joins symptoms of one resource, and of resources with a declared dependency whose onsets are close. */
export function group(snapshot: Snapshot, found: readonly Symptom[]): Group[] {
  const refs = [...new Set(found.map((s) => s.ref))].sort();
  const parent = new Map(refs.map((ref) => [ref, ref]));
  const root = (ref: string): string => { let at = ref; while (parent.get(at) !== at) at = parent.get(at) ?? at; return at; };
  const onset = (ref: string): number | null => {
    const known = found.flatMap((s) => (s.ref === ref && s.onset !== null ? [s.onset] : []));
    return known.length ? Math.min(...known) : null;
  };
  for (const ref of refs) {
    const spec = snapshot.services.get(ref)?.spec;
    if (spec?.kind !== "worker") continue;
    for (const { ref: other } of spec.policy.dependencies) {
      if (!parent.has(other)) continue;
      const a = onset(ref), b = onset(other);
      // Without both times the declared dependency is enough. The case then says that the order is unknown.
      if (a === null || b === null || Math.abs(a - b) <= TOGETHER) parent.set(root(ref), root(other));
    }
  }
  const groups = new Map<string, string[]>();
  for (const ref of refs) groups.set(root(ref), [...(groups.get(root(ref)) ?? []), ref]);
  return [...groups.values()].map((members) => ({ refs: members, symptoms: found.filter((s) => members.includes(s.ref)) }));
}
