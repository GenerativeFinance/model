import { MINUTE, byText } from "../metrics/basics.ts";
import type { Category, EventRecord } from "../events/normalize.ts";
import { deploymentOf, type Snapshot } from "./observe.ts";
import type { Group, Symptom, SymptomKind } from "./symptoms.ts";

export type Cause =
  | "release" | "configuration_mismatch" | "permission_failure" | "dependency_outage" | "queue_congestion" | "database_errors" | "usage_growth" | "security_activity" | "telemetry_delay";

/** True, false, or null when the evidence is missing. Null never counts as either. */
type Answer = boolean | null;

export interface Prediction {
  readonly name: string;
  readonly weight: number;
  /** When false, this cause is ruled out. */
  readonly essential: boolean;
  readonly holds: Answer;
}

export interface Hypothesis {
  readonly cause: Cause;
  readonly ref: string;
  readonly predictions: readonly Prediction[];
  /** Share of the evidence weight that agrees, if everything missing disagrees and if it agrees. */
  readonly lowBps: number;
  readonly highBps: number;
  readonly ruledOut: boolean;
  readonly counterfactual: string;
  /** The smallest further read that could decide it. */
  readonly nextStep: string;
}

export interface Diagnosis {
  readonly leading: Hypothesis | null;
  readonly confidence: "high" | "medium" | "none";
  readonly alternatives: readonly Hypothesis[];
  readonly missing: readonly string[];
  /** Evidence like this can only agree with a cause. Nothing here proves one. */
  readonly relation: "consistent_with";
  readonly established: false;
}

const BEFORE = 30 * MINUTE;
const SLACK = 5 * MINUTE;
const ENOUGH = 6_000;
const MARGIN = 1_500;

const COUNTERFACTUAL: Readonly<Record<Cause, string>> = {
  release: "If the release caused this, the previous version would show no rise in the same window, and errors would end after a return to it.",
  configuration_mismatch: "If the configuration caused this, the same version with the required settings would work, and other services with them would be unaffected.",
  permission_failure: "If a permission caused this, calls that do not need it would still succeed, and nothing would change without a grant being restored.",
  dependency_outage: "If the dependency caused this, requests that do not reach it would succeed, and errors would end when it recovers without any change here.",
  queue_congestion: "If the queue caused this, the consumer would be free of errors, and the backlog would fall once consumption exceeds arrivals.",
  database_errors: "If the database caused this, requests that do not use it would succeed, and the same query would fail outside this service as well.",
  usage_growth: "If demand caused this, usage per request would be unchanged while requests rose by the same factor.",
  security_activity: "If targeted activity explains the rise, blocked requests will cluster by rule or route while ordinary traffic may remain steady.",
  telemetry_delay: "If only telemetry is late, the missing period will show normal values once it arrives, and the service answers normally now.",
};
const NEXT: Readonly<Record<Cause, string>> = {
  release: "compare_error_share_by_version", configuration_mismatch: "read_worker_settings", permission_failure: "read_audit_log_for_permission_changes",
  dependency_outage: "read_dependency_health_and_status_page", queue_congestion: "read_queue_consumers_and_depth", database_errors: "read_database_status_and_recent_migrations",
  usage_growth: "read_usage_by_route_or_client_class",
  security_activity: "compare_redacted_rule_and_route_counts_with_request_volume",
  telemetry_delay: "read_same_window_again_later",
};

function onsetFor(symptoms: readonly Symptom[]): number | null {
  const dated = symptoms.flatMap((s) => s.onset === null ? [] : [s.onset]);
  return dated.length ? Math.min(...dated) : null;
}

export function failureOnset(symptoms: readonly Symptom[]): number | null {
  return onsetFor(symptoms.filter((symptom) => symptom.kind === "errors" || symptom.kind === "unavailable" || symptom.kind === "not_ready" || symptom.kind === "latency"));
}

interface ServingRelease { readonly at: number; readonly version: string }

function releaseSignal(snapshot: Snapshot, ref: string, onset: number | null): { timely: Answer; matches: Answer; active: ServingRelease | null } {
  const blank = { timely: null, matches: null, active: null };
  const facts = snapshot.services.get(ref);
  const deployments = deploymentOf(facts)?.deployments;
  if (onset === null || !deployments || deployments.some((d) => d.at > snapshot.at)) return blank;
  // The onset is a bucket start. Within that bucket the order is unknown. A later deployment cannot explain it.
  const onsetEnd = onset + (facts?.requests?.bucketMs ?? SLACK);
  const nearby = deployments.filter((d) => d.at >= onset - BEFORE && d.at < onsetEnd);
  if (nearby.length === 0) return { ...blank, timely: false };
  if (nearby.length !== 1) return blank;

  const candidate = nearby[0]!;
  const result = { ...blank, timely: true };
  const [sole] = candidate.versions;
  if (candidate.versions.length !== 1 || sole?.shareBps !== 10_000) return result;

  const { timeline } = snapshot;
  // Later rollouts end the cohort. The ingest tail can shorten it, while an interior gap leaves the comparison open.
  const next = Math.min(...deployments.filter((d) => d.at > candidate.at).map((d) => d.at));
  const observedTo = Math.min(snapshot.at, timeline.window.to);
  const from = Math.max(candidate.at, onset - BEFORE);
  const to = Math.min(next, observedTo, ...timeline.gaps
    .filter((g) => g.category === "log" && g.reason === "not_yet_ingested" && g.to >= observedTo).map((g) => g.from));
  if (timeline.window.from > from || from >= to || timeline.gaps.some((g) => g.category === "log" && g.from < to && g.to > from)) return result;
  const failing = timeline.entries.filter((e) => e.category === "log" && e.ref === ref && e.eventTime >= from && e.eventTime < to &&
    !e.skewed && e.observedTime <= snapshot.at && e.code !== "ok" && e.code !== "unclassified");
  if (failing.length < 3 || failing.some((e) => e.version === null)) return result;
  const matches = failing.filter((e) => e.version === sole.version).length * 10 >= failing.length * 8;
  return { timely: true, matches, active: matches && next === Infinity ? { at: candidate.at, version: sole.version } : null };
}

/** A rollback proposal needs the exact deployment that the logs support and that still serves all traffic. */
export function servingRelease(snapshot: Snapshot, ref: string, symptoms: readonly Symptom[]): ServingRelease | null {
  return releaseSignal(snapshot, ref, failureOnset(symptoms.filter((s) => s.ref === ref))).active;
}

export function releaseVersion(snapshot: Snapshot, ref: string, symptoms: readonly Symptom[]): string | null {
  return servingRelease(snapshot, ref, symptoms)?.version ?? null;
}

export function hypotheses(snapshot: Snapshot, group: Group): Hypothesis[] {
  const { timeline, services } = snapshot;
  const byCategory = new Map<Category, EventRecord[]>();
  for (const event of timeline.entries) {
    if (event.skewed || event.observedTime > snapshot.at || event.eventTime >= snapshot.at) continue;
    const rows = byCategory.get(event.category) ?? [];
    rows.push(event);
    byCategory.set(event.category, rows);
  }
  const blind = (category: Category): boolean =>
    timeline.gaps.some((g) => g.category === category && g.reason !== "sampled" && g.reason !== "sampling_unknown" && !(g.reason === "not_yet_ingested" && g.to - g.from <= 10 * MINUTE));
  // Finding an event proves it. Not finding one proves its absence only in a complete stream.
  const seen = (category: Category, test: (event: EventRecord) => boolean): Answer =>
    byCategory.get(category)?.some(test) ? true
      : blind(category) || timeline.gaps.some((g) => g.category === category && (g.reason === "sampled" || g.reason === "sampling_unknown")) ? null : false;
  const out: Hypothesis[] = [];

  for (const ref of group.refs) {
    const facts = services.get(ref);
    if (!facts) continue;
    const { spec, verdict } = facts;
    const mine = group.symptoms.filter((s) => s.ref === ref);
    const has = (...kinds: SymptomKind[]): boolean => mine.some((s) => kinds.includes(s.kind));
    const onset = onsetFor(mine);
    const failedAt = failureOnset(mine);
    const anchor = failedAt ?? onset;
    const during = (e: EventRecord): boolean => e.eventTime < timeline.window.to && (anchor === null || e.eventTime >= anchor - BEFORE);
    const check = (name: string): string => verdict.checks.find((c) => c.name === name)?.result ?? "none";
    const known = (name: string, wanted: string): Answer => { const r = check(name); return r === "unknown" || r === "none" ? null : r === wanted; };
    const add = (cause: Cause, about: string, predictions: readonly Prediction[]): void => {
      const all = predictions.reduce((sum, p) => sum + p.weight, 0);
      const agree = predictions.reduce((sum, p) => sum + (p.holds === true ? p.weight : 0), 0);
      const open = predictions.reduce((sum, p) => sum + (p.holds === null ? p.weight : 0), 0);
      out.push({
        cause, ref: about, predictions, ruledOut: predictions.some((p) => p.essential && p.holds === false),
        lowBps: Math.floor((agree * 10_000) / all), highBps: Math.floor(((agree + open) * 10_000) / all),
        counterfactual: COUNTERFACTUAL[cause], nextStep: NEXT[cause],
      });
    };
    const p = (name: string, weight: number, holds: Answer, essential = false): Prediction => ({ name, weight, holds, essential });

    if (has("security_spike")) {
      add("security_activity", ref, [
        p("scoped_security_events_above_baseline", 4, true, true),
        p("security_events_concentrated_by_rule_or_route", 2, null),
      ]);
    }
    if (spec.kind === "worker") {
      const { timely: released, matches: onNew } = releaseSignal(snapshot, ref, failedAt);
      const unhealthy = spec.policy.dependencies.map(({ ref: dep }) => ({ dep, state: services.get(dep)?.verdict.state }));
      const broken = unhealthy.filter(({ state }) => state === "unavailable" || state === "degraded" || state === "configuration_mismatch");
      const upstreamFine: Answer = unhealthy.some(({ state }) => state === undefined || state === "unknown") ? null : broken.length === 0;
      const denied = seen("log", (e) => e.ref === ref && during(e) && e.code === "permission_denied");
      const unbound = seen("log", (e) => e.ref === ref && during(e) && e.code === "binding_missing");
      // The deployment list says that the expected version is active and the endpoint reports another one. One of the two is
      // wrong, and nothing here shows which, so this contradiction supports no cause.
      const contradicted = verdict.checks.some((c) => c.name === "release" && c.reason === "endpoint_reports_other_version");
      const mismatch: Answer = check("bindings") === "mismatch" || (check("release") === "mismatch" && !contradicted) ? true
        : check("bindings") === "unknown" || contradicted ? null : false;
      const troubled = has("errors", "latency", "not_ready", "unavailable");
      if (troubled) {
        add("release", ref, [
          p("deployment_shortly_before_onset", 4, released, true), p("errors_mostly_on_new_version", 3, onNew, true),
          p("dependencies_healthy", 2, upstreamFine), p("configuration_matches", 2, mismatch === null ? null : !mismatch),
          p("no_permission_errors", 1, denied === null ? null : !denied),
        ]);
        add("permission_failure", ref, [
          p("permission_errors_in_logs", 4, denied, true),
          p("permission_changed_before_onset", 3, failedAt === null ? null : seen("audit", (e) => e.ref === ref && e.code === "permission_changed" && e.eventTime <= failedAt && e.eventTime >= failedAt - BEFORE)),
          p("no_deployment_before_onset", 1, released === null ? null : !released), p("configuration_matches", 1, mismatch === null ? null : !mismatch),
        ]);
      }
      const database = troubled ? seen("log", (e) => e.ref === ref && during(e) && e.code === "database_error") : false;
      // Database errors are only in the logs. Without the logs this explanation has to stay on the list.
      if (database !== false) {
        add("database_errors", ref, [
          p("database_errors_in_logs", 5, database, true), p("no_deployment_before_onset", 2, released === null ? null : !released),
          p("configuration_matches", 1, mismatch === null ? null : !mismatch), p("dependencies_healthy", 1, upstreamFine),
        ]);
      }
      if (troubled || has("binding", "release_mismatch")) {
        add("configuration_mismatch", ref, [
          p("declared_and_actual_differ", 5, mismatch, true),
          // A wrong release leaves no binding errors, so their absence says nothing there.
          ...(check("release") === "mismatch" ? [] : [p("binding_errors_in_logs", 2, unbound)]),
          p("settings_or_release_changed", 2, released === true ? true : seen("audit", (e) => e.ref === ref && during(e) && e.code === "settings_changed")),
        ]);
      }
      for (const { dep, state } of unhealthy) {
        const other = services.get(dep);
        if (!troubled || (state !== undefined && state === "healthy")) continue;
        const theirs = group.symptoms.filter((s) => s.ref === dep).flatMap((s) => (s.onset === null ? [] : [s.onset]));
        const change = deploymentOf(other)?.deployments.some((d) => theirs.length > 0 && d.at <= Math.min(...theirs) + SLACK && d.at >= Math.min(...theirs) - BEFORE);
        const at = (name: string): string | undefined => other?.verdict.checks.find((c) => c.name === name)?.result;
        const deeper = other?.verdict.checks.some((c) => c.name.startsWith("dependency:") && c.result !== "ok" && c.result !== "unknown");
        const refused = seen("log", (e) => e.ref === dep && ["permission_denied", "database_error", "dependency_timeout", "dependency_error"].includes(e.code));
        // A dependency that has a change, a wrong setting, a failing database or trouble with a dependency of its own is not where the trouble began.
        // Unread evidence about it leaves that open.
        const own: Answer = other?.spec.kind !== "worker" ? false
          : at("bindings") === "mismatch" || at("release") === "mismatch" || change === true || deeper || refused === true ? true
            : deploymentOf(other) === null || at("bindings") === "unknown" || refused === null ? null : false;
        add("dependency_outage", dep, [
          p("dependency_unhealthy", 4, state === undefined || state === "unknown" ? null : true, true),
          p("dependency_errors_in_logs", 3, seen("log", (e) => e.ref === ref && during(e) && (e.code === "dependency_timeout" || e.code === "dependency_error"))),
          p("dependency_failed_first", 1, failedAt === null || theirs.length === 0 ? null : Math.min(...theirs) <= failedAt + SLACK),
          p("no_change_here_before_onset", 2, released === null ? null : !released && mismatch !== true),
          // A dependency with a change of its own is explained by that change.
          p("no_own_cause_at_dependency", 1, own === null ? null : !own, true),
        ]);
      }
      if (has("backlog") || check("queue") === "unknown") {
        add("queue_congestion", ref, [
          p("backlog_above_limit", 4, known("queue", "degraded"), true), p("consumer_without_errors", 3, known("availability", "ok")),
          p("retries_or_dead_letters", 1, seen("log", (e) => e.ref === ref && (e.code === "queue_retry" || e.code === "queue_dead_letter"))),
          p("no_deployment_before_onset", 1, released === null ? null : !released),
        ]);
      }
      if (has("usage_spike") || facts.usageAnomalies === null) {
        add("usage_growth", ref, [
          p("usage_above_earlier_days", 5, facts.usageAnomalies === null ? null : facts.usageAnomalies.found.length > 0, true),
          p("service_without_errors", 2, known("availability", "ok")), p("no_deployment_before_onset", 1, released === null ? null : !released),
        ]);
      }
      if (has("telemetry_gap")) {
        add("telemetry_delay", ref, [
          p("newest_data_is_old_or_absent", 4, true, true), p("endpoint_ready_now", 4, known("probe", "ok"), true),
          p("no_failures_in_logs", 1, ((): Answer => { const s = seen("log", (e) => e.ref === ref && e.code !== "ok" && e.code !== "unclassified"); return s === null ? null : !s; })()),
        ]);
      }
    }
  }
  return out.sort((a, b) => Number(a.ruledOut) - Number(b.ruledOut) || b.lowBps - a.lowBps || b.highBps - a.highBps || byText(a.cause, b.cause) || byText(a.ref, b.ref));
}

export function diagnose(snapshot: Snapshot, group: Group): Diagnosis {
  const seen = new Set<string>();
  // Two services may point at the same dependency. The better supported statement stays.
  const all = hypotheses(snapshot, group).filter((h) => { const key = `${h.cause}|${h.ref}`; const first = !seen.has(key); seen.add(key); return first; });
  const open = all.filter((h) => !h.ruledOut);
  const [first, ...rest] = open;
  const essentialMissing = first?.predictions.some((x) => x.essential && x.holds === null) ?? true;
  const next = Math.max(0, ...rest.map((h) => h.lowBps));
  const leads = first !== undefined && !essentialMissing && first.lowBps >= ENOUGH && first.lowBps - next >= MARGIN;
  const clear = leads && rest.every((h) => h.highBps < first.lowBps);
  const missing = new Set<string>();
  for (const h of open) for (const x of h.predictions) if (x.holds === null) missing.add(`${h.cause}:${x.name}`);
  for (const gap of snapshot.timeline.gaps) missing.add(`${gap.category}:${gap.reason}`);
  return {
    leading: leads ? first : null, confidence: clear ? "high" : leads ? "medium" : "none",
    alternatives: leads ? [...rest, ...all.filter((h) => h.ruledOut)] : all,
    missing: [...missing].sort(), relation: "consistent_with", established: false,
  };
}
