import { SignalError, digest, must, stamp, type Window } from "./basics.ts";
import { peak, total, type Series } from "./query.ts";
import { isAvailable, type DeploymentReading, type QueueReading, type ReleaseStatus, type Unavailable } from "./readings.ts";

/** Null switches a rule off. There are no default targets: an owner has to set them. */
export interface HealthPolicy {
  readonly id: string;
  readonly ref: string;
  readonly availability: { readonly targetBps: number; readonly unavailableErrorBps: number; readonly minimumRequests: number };
  readonly latency: { readonly p99Max: number; readonly unit: "microseconds"; readonly toleratedBuckets: number } | null;
  /** Share of the period's error budget that may be used before the service counts as degraded. */
  readonly errorBudget: { readonly usedMaxBps: number } | null;
  readonly dependencies: readonly { readonly ref: string; readonly required: boolean }[];
  readonly freshnessMs: number;
  readonly minimumCoverageBps: number;
  readonly queue: { readonly ref: string; readonly maxMessages: number; readonly maxAgeMs: number } | null;
  readonly release: { readonly version: string } | null;
  readonly bindings: readonly { readonly name: string; readonly ref: string }[];
}

/** Result of one owned health endpoint. It is chosen by `checkId` from a fixed register, never by address. */
export interface Probe {
  readonly checkId: string;
  readonly observedAt: number;
  readonly status: number | null;
  readonly ready: boolean | null;
  readonly version: string | null;
}

export interface BindingState {
  readonly observedAt: number;
  readonly bindings: readonly { readonly name: string; readonly ref: string | null }[];
}

export type HealthState = "healthy" | "degraded" | "unavailable" | "unknown" | "configuration_mismatch";

export interface HealthInput {
  readonly now: number;
  readonly requests: Series | null;
  readonly errors: Series | null;
  readonly status: Series | null;
  readonly latency: Series | null;
  /** Same metrics over the longer error-budget period. */
  readonly budgetRequests: Series | null;
  readonly budgetErrors: Series | null;
  readonly probe: Probe | null;
  readonly queue: QueueReading | Unavailable | null;
  readonly deployment: DeploymentReading | Unavailable | null;
  readonly review: ReleaseStatus | null;
  readonly bindings: BindingState | Unavailable | null;
  readonly dependencies: ReadonlyMap<string, HealthState>;
}

export type CheckName =
  | "availability" | "http_status" | "probe" | "latency" | "error_budget" | "queue" | "freshness" | "release" | "bindings" | `dependency:${string}`;

export interface Check {
  readonly name: CheckName;
  readonly result: "ok" | "degraded" | "failed" | "mismatch" | "unknown";
  readonly reason: string;
  /** Numbers and identities that the result rests on. */
  readonly evidence: Readonly<Record<string, string | number | boolean | null>>;
}

export interface HealthVerdict {
  readonly ref: string;
  readonly policy: string;
  readonly at: number;
  readonly state: HealthState;
  readonly reasons: readonly string[];
  readonly checks: readonly Check[];
  readonly digest: string;
}

/** Mismatched buckets cannot be combined into an error share. Missing buckets on both sides still affect coverage. */
export function pairedCountsProblem(requests: Series, errors: Series): "signals_not_aligned" | "conflicting_counts" | null {
  if (requests.ref !== errors.ref || requests.bucketMs !== errors.bucketMs ||
    requests.window.from !== errors.window.from || requests.window.to !== errors.window.to) return "signals_not_aligned";
  const buckets = (series: Series): Map<number, number | null> => {
    const totals = new Map<number, number | null>();
    for (const point of series.points) {
      const known = totals.get(point.from);
      const value = point.value;
      totals.set(point.from, value === null || known === null || point.to - point.from !== series.bucketMs ? null : (known ?? 0) + value);
    }
    return totals;
  };
  const expected = buckets(requests), actual = buckets(errors);
  if (expected.size !== actual.size) return "signals_not_aligned";
  for (const [at, asked] of expected) {
    const failed = actual.get(at);
    if (failed === undefined || (asked === null) !== (failed === null)) return "signals_not_aligned";
    if (asked === null || failed === null) continue;
    if (!Number.isFinite(asked) || !Number.isFinite(failed) || asked < 0 || failed < 0 || failed > asked) return "conflicting_counts";
  }
  return null;
}

/** 95 % Wilson interval of an error share, in basis points. */
export function shareInterval(errors: number, counted: number): { readonly low: number; readonly high: number } {
  if (!Number.isFinite(counted) || !Number.isFinite(errors) || counted <= 0 || errors < 0 || errors > counted) return { low: 0, high: 10_000 };
  const z = 1.96, p = Math.min(1, errors / counted), n = counted;
  const middle = p + (z * z) / (2 * n);
  const spread = z * Math.sqrt((p * (1 - p)) / n + (z * z) / (4 * n * n));
  const scale = 1 + (z * z) / n;
  return { low: Math.max(0, ((middle - spread) / scale) * 10_000), high: Math.min(10_000, ((middle + spread) / scale) * 10_000) };
}

const unknown = (name: CheckName, reason: string, evidence: Check["evidence"] = {}): Check => ({ name, result: "unknown", reason, evidence });

function errorShare(name: CheckName, policy: HealthPolicy, requests: Series | null, errors: Series | null, bad: (group: string | null) => boolean): Check {
  if (!requests || !errors || requests.state === "unavailable" || errors.state === "unavailable") {
    return unknown(name, "signal_unavailable", { requests: requests?.reason ?? null, errors: errors?.reason ?? null });
  }
  const problem = pairedCountsProblem(requests, errors);
  if (problem) return unknown(name, problem);
  const all = total(requests), failed = total(errors, bad);
  const asked = must(all.value, "requests"), wrong = must(failed.value, "errors");
  const coverage = Math.min(requests.coverageBps, errors.coverageBps);
  const evidence = {
    requests: asked, errors: wrong, estimate: all.estimate || failed.estimate, coverageBps: coverage, missingBuckets: all.missingBuckets,
    window: `${stamp(requests.window.from)}/${stamp(requests.window.to)}`, source: requests.source?.digest ?? null,
  };
  if (asked === 0) return unknown(name, "no_traffic", evidence);
  const share = Math.min(10_000, (wrong / asked) * 10_000);
  // For sampled data only the counted rows carry information, so the interval uses them and not the scaled total.
  let low = share, high = share;
  if (all.estimate || failed.estimate) {
    if (all.counted === null) return unknown(name, "sampling_unknown", evidence);
    ({ low, high } = shareInterval((share / 10_000) * all.counted, all.counted));
  }
  const full = { ...evidence, errorBps: Math.round(share), lowBps: Math.floor(low), highBps: Math.ceil(high) };
  const allowed = 10_000 - policy.availability.targetBps;
  if (asked < policy.availability.minimumRequests) return unknown(name, "too_few_requests", full);
  if (low >= policy.availability.unavailableErrorBps) return { name, result: "failed", reason: "error_share_above_limit", evidence: full };
  if (low > allowed) return { name, result: "degraded", reason: "error_share_above_target", evidence: full };
  if (coverage < policy.minimumCoverageBps) return unknown(name, "coverage_too_low", full);
  if (high > allowed) return unknown(name, share > allowed ? "sample_cannot_confirm_errors" : "sample_cannot_confirm_target", full);
  return { name, result: "ok", reason: "within_target", evidence: full };
}

function probeCheck(policy: HealthPolicy, probe: Probe | null, now: number): Check {
  if (!probe || probe.status === null) return unknown("probe", "probe_unavailable");
  const evidence = { checkId: probe.checkId, status: probe.status, ready: probe.ready, at: stamp(probe.observedAt) };
  if (probe.observedAt > now + 60_000) return unknown("probe", "clock_skew", evidence);
  if (now - probe.observedAt > policy.freshnessMs) return unknown("probe", "probe_stale", evidence);
  if (probe.status >= 500) return { name: "probe", result: "failed", reason: "endpoint_error", evidence };
  if (probe.status >= 400) return unknown("probe", "endpoint_refused", evidence);
  if (probe.ready === null) return unknown("probe", "readiness_not_stated", evidence);
  return probe.ready ? { name: "probe", result: "ok", reason: "ready", evidence } : { name: "probe", result: "degraded", reason: "not_ready_despite_response", evidence };
}

function latencyCheck(policy: HealthPolicy, series: Series | null): Check {
  const rule = must(policy.latency, "latency_rule");
  if (!series || series.state === "unavailable") return unknown("latency", "signal_unavailable", { reason: series?.reason ?? null });
  if (series.metric !== "duration" || series.ref !== policy.ref || series.statistic !== "p99" || series.unit !== rule.unit) throw new SignalError("invalid", "latency_series_mismatch");
  // Percentiles of buckets are compared one by one. They are never added or averaged.
  const over = new Set(series.points.filter((p) => p.value !== null && p.value > rule.p99Max).map((p) => p.from)).size;
  const evidence = { bucketsOver: over, tolerated: rule.toleratedBuckets, limit: rule.p99Max, highestBucketP99: peak(series)?.value ?? null, coverageBps: series.coverageBps };
  if (over > rule.toleratedBuckets) return { name: "latency", result: "degraded", reason: "p99_above_target", evidence };
  if (series.coverageBps < policy.minimumCoverageBps) return unknown("latency", "coverage_too_low", evidence);
  return { name: "latency", result: "ok", reason: "within_target", evidence };
}

function budgetCheck(policy: HealthPolicy, input: HealthInput): Check {
  const rule = must(policy.errorBudget, "budget_rule");
  const { budgetRequests: requests, budgetErrors: errors } = input;
  if (!requests || !errors || requests.state === "unavailable" || errors.state === "unavailable") return unknown("error_budget", "signal_unavailable");
  const problem = pairedCountsProblem(requests, errors);
  if (problem) return unknown("error_budget", problem);
  const asked = must(total(requests).value, "requests"), wrong = must(total(errors).value, "errors");
  const allowed = (asked * (10_000 - policy.availability.targetBps)) / 10_000;
  if (asked === 0) return unknown("error_budget", "no_traffic");
  const used = allowed === 0 ? (wrong > 0 ? 1_000_000 : 0) : Math.min(1_000_000, Math.round((wrong / allowed) * 10_000));
  const evidence = { requests: asked, errors: wrong, usedBps: used, limitBps: rule.usedMaxBps, coverageBps: Math.min(requests.coverageBps, errors.coverageBps), estimate: total(requests).estimate || total(errors).estimate };
  if (used > rule.usedMaxBps) return { name: "error_budget", result: "degraded", reason: "budget_used", evidence };
  if (evidence.coverageBps < policy.minimumCoverageBps) return unknown("error_budget", "coverage_too_low", evidence);
  return { name: "error_budget", result: "ok", reason: "budget_left", evidence };
}

function queueCheck(policy: HealthPolicy, reading: HealthInput["queue"], now: number): Check {
  const rule = must(policy.queue, "queue_rule");
  if (!reading || !isAvailable<QueueReading>(reading)) return unknown("queue", "signal_unavailable", { reason: reading && "unavailable" in reading ? reading.unavailable : null });
  const evidence = { ref: reading.ref, messages: reading.backlogMessages, oldestAgeMs: reading.oldestAgeMs, maxMessages: rule.maxMessages, maxAgeMs: rule.maxAgeMs, at: stamp(reading.observedAt) };
  if (reading.ref !== rule.ref) throw new SignalError("invalid", "queue_ref_mismatch");
  if (now - reading.observedAt > policy.freshnessMs) return unknown("queue", "reading_stale", evidence);
  if (reading.backlogMessages > rule.maxMessages) return { name: "queue", result: "degraded", reason: "backlog_above_limit", evidence };
  if ((reading.oldestAgeMs ?? 0) > rule.maxAgeMs) return { name: "queue", result: "degraded", reason: "messages_too_old", evidence };
  return { name: "queue", result: "ok", reason: "within_limit", evidence };
}

function releaseCheck(policy: HealthPolicy, input: HealthInput): Check {
  const wanted = must(policy.release, "release_rule").version;
  const reading = input.deployment;
  if (!reading || !isAvailable<DeploymentReading>(reading)) return unknown("release", "signal_unavailable", { wanted });
  const active = reading.deployments[0];
  if (!active) return unknown("release", "no_deployment_listed", { wanted });
  const share = active.versions.find((v) => v.version === wanted)?.shareBps ?? 0;
  const evidence = {
    wanted, shareBps: share, deployedAt: stamp(active.at), probeVersion: input.probe?.version ?? null,
    evidenceDigest: input.review?.evidenceDigest ?? null, recorded: input.review?.deployment ?? null, reviewFindings: input.review?.findings.length ?? null,
  };
  if (share === 0) return { name: "release", result: "mismatch", reason: "expected_version_not_active", evidence };
  if (share === 10_000 && input.probe?.version && input.probe.version !== wanted) return { name: "release", result: "mismatch", reason: "endpoint_reports_other_version", evidence };
  if (share < 10_000) return { name: "release", result: "ok", reason: "gradual_rollout", evidence };
  return { name: "release", result: "ok", reason: "expected_version_active", evidence };
}

function bindingCheck(policy: HealthPolicy, state: HealthInput["bindings"]): Check {
  if (!state || !isAvailable<BindingState>(state)) return unknown("bindings", "signal_unavailable");
  const found = new Map(state.bindings.map((b) => [b.name, b.ref]));
  const missing = policy.bindings.filter((b) => !found.has(b.name)).map((b) => b.name);
  const wrong = policy.bindings.filter((b) => found.has(b.name) && found.get(b.name) !== b.ref).map((b) => b.name);
  const evidence = { required: policy.bindings.length, missing: missing.join(",") || null, wrongTarget: wrong.join(",") || null, at: stamp(state.observedAt) };
  if (missing.length) return { name: "bindings", result: "mismatch", reason: "required_binding_missing", evidence };
  if (wrong.length) return { name: "bindings", result: "mismatch", reason: "binding_points_elsewhere", evidence };
  return { name: "bindings", result: "ok", reason: "all_present", evidence };
}

function freshnessCheck(policy: HealthPolicy, series: Series | null, now: number): Check {
  if (!series || series.newest === null) return unknown("freshness", "signal_unavailable");
  const age = now - series.newest;
  const evidence = { newest: stamp(series.newest), ageMs: age, limitMs: policy.freshnessMs };
  return age > policy.freshnessMs ? unknown("freshness", "telemetry_late", evidence) : { name: "freshness", result: "ok", reason: "recent", evidence };
}

export function checkPolicy(policy: HealthPolicy): HealthPolicy {
  const share = (value: number): boolean => Number.isSafeInteger(value) && value >= 0 && value <= 10_000;
  const positive = (value: number): boolean => Number.isSafeInteger(value) && value > 0;
  const { availability: a, queue: q } = policy;
  const sound = share(a.targetBps) && share(a.unavailableErrorBps) && a.unavailableErrorBps > 10_000 - a.targetBps && positive(a.minimumRequests)
    && positive(policy.freshnessMs) && share(policy.minimumCoverageBps) && policy.minimumCoverageBps > 0
    && (policy.latency === null || positive(policy.latency.p99Max))
    && (q === null || (positive(q.maxMessages) && positive(q.maxAgeMs)))
    && !policy.dependencies.some((d) => d.ref === policy.ref);
  if (!sound) throw new SignalError("invalid", "health_policy_malformed");
  return policy;
}

/**
 * Known trouble decides before missing evidence, and missing evidence before health. So a service is `healthy` only when
 * every configured check is ok, and a good HTTP answer never hides a missing binding.
 */
export function assessHealth(policy: HealthPolicy, input: HealthInput): HealthVerdict {
  checkPolicy(policy);
  const { now } = input;
  const checks: Check[] = [errorShare("availability", policy, input.requests, input.errors, () => true)];
  if (input.status) checks.push(errorShare("http_status", policy, input.status, input.status, (group) => group !== null && /^5\d\d$/.test(group)));
  checks.push(probeCheck(policy, input.probe, now), freshnessCheck(policy, input.requests, now));
  if (policy.latency) checks.push(latencyCheck(policy, input.latency));
  if (policy.errorBudget) checks.push(budgetCheck(policy, input));
  if (policy.queue) checks.push(queueCheck(policy, input.queue, now));
  if (policy.release) checks.push(releaseCheck(policy, input));
  if (policy.bindings.length) checks.push(bindingCheck(policy, input.bindings));
  for (const { ref, required } of policy.dependencies) {
    const state = input.dependencies.get(ref);
    const name = `dependency:${ref}` as const;
    const evidence = { state: state ?? null, required };
    if (state === undefined || state === "unknown") checks.push(unknown(name, "dependency_unknown", evidence));
    else if (state === "healthy") checks.push({ name, result: "ok", reason: "dependency_healthy", evidence });
    else checks.push({ name, result: required && state === "unavailable" ? "failed" : "degraded", reason: `dependency_${state}`, evidence });
  }
  const has = (result: Check["result"]): boolean => checks.some((c) => c.result === result);
  const probe = must(checks.find((c) => c.name === "probe"), "probe_check");
  // A quiet service with a fresh, ready endpoint is healthy as far as anyone can tell. Any other gap leaves it unknown.
  const quiet = (c: Check): boolean => c.result === "unknown" && c.reason === "no_traffic" && probe.result === "ok";
  const state: HealthState = has("failed") ? "unavailable" : has("mismatch") ? "configuration_mismatch" : has("degraded") ? "degraded"
    : checks.some((c) => c.result === "unknown" && !quiet(c)) ? "unknown" : "healthy";
  const reasons = checks.filter((c) => c.result !== "ok" && !quiet(c)).map((c) => `${c.name}:${c.reason}`);
  const body = { ref: policy.ref, policy: digest(policy), at: now, state, reasons, checks };
  return { ...body, digest: digest(body) };
}

export function sameWindow(a: Window, b: Window): boolean {
  return a.from === b.from && a.to === b.to;
}
