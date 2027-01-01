import { DAY, HOUR, MINUTE, SignalError, byText, must, type Window } from "../metrics/basics.ts";
import { assessHealth, type BindingState, type HealthPolicy, type HealthState, type HealthVerdict, type Probe } from "../metrics/health.ts";
import { peak, query, slice, type CallBudget, type Clock, type Series, type SignalPort, type Usage } from "../metrics/query.ts";
import { deploymentReading, isAvailable, queueReading, type DeploymentReading, type QueueReading, type ReadPort, type ReleaseStatus, type Unavailable } from "../metrics/readings.ts";
import { authorize, permits, type Scope } from "../metrics/scope.ts";
import { TYPICAL_DELAY, type DatasetSettings, type TemplateId } from "../metrics/templates.ts";
import { collectTimeline, type EventPort, type Timeline } from "../events/index.ts";
import { HOURLY, anomalies, type Anomaly, type Sample } from "../cost/analysis.ts";

/** An owned Worker is measured. An external dependency is known only through one owned readiness check. */
export type ServiceSpec =
  | { readonly kind: "worker"; readonly ref: string; readonly policy: HealthPolicy; readonly checkId: string }
  | { readonly kind: "external"; readonly ref: string; readonly checkId: string; readonly freshnessMs: number };

export interface Ports {
  readonly signals: SignalPort;
  readonly reads: ReadPort;
  readonly events: EventPort;
  settings(template: TemplateId): DatasetSettings | undefined;
  /** Runs a registered check of an owned endpoint. The address stays with the host. */
  probe(checkId: string): Promise<Probe | null>;
  bindings(ref: string): Promise<BindingState | Unavailable>;
  /** Approved hourly usage rollups. Null when there are none. */
  usage(ref: string): Promise<readonly Sample[] | null>;
  review(ref: string): ReleaseStatus | null;
}

export interface ServiceFacts {
  readonly spec: ServiceSpec;
  readonly verdict: HealthVerdict;
  /** Error and request counts of the last day, in one read. */
  readonly requests: Series | null;
  readonly errors: Series | null;
  readonly queue: QueueReading | Unavailable | null;
  readonly deployment: DeploymentReading | Unavailable | null;
  readonly usageAnomalies: { readonly found: readonly Anomaly[]; readonly undecided: number } | null;
  readonly runtime?: RuntimeEvidence;
}

interface RuntimePeak {
  readonly peak: ReturnType<typeof peak>;
  readonly coverageBps: number;
  readonly sampling: Series["sampling"];
  readonly reason: Series["reason"];
}

export interface RuntimeEvidence {
  readonly window: Window;
  readonly cpu: RuntimePeak;
  readonly wall: RuntimePeak;
}

function runtimePeak(series: Series | undefined): RuntimePeak {
  return series ? { peak: peak(series), coverageBps: series.coverageBps, sampling: series.sampling, reason: series.reason }
    : { peak: null, coverageBps: 0, sampling: "unknown", reason: "not_reported" };
}

export interface Snapshot {
  readonly project: string;
  readonly env: string;
  readonly at: number;
  readonly window: Window;
  readonly services: ReadonlyMap<string, ServiceFacts>;
  readonly timeline: Timeline;
  readonly usage: Usage;
}

export const EVALUATION = 30 * MINUTE;
export const EVENT_PERIOD = 2 * HOUR;

/** Dependencies first. A cycle has no order and is refused. */
export function ordered(specs: readonly ServiceSpec[]): ServiceSpec[] {
  const known = new Map(specs.map((spec) => [spec.ref, spec]));
  if (known.size !== specs.length) throw new SignalError("invalid", "service_repeated");
  const done: ServiceSpec[] = [];
  const state = new Map<string, "open" | "done">();
  const visit = (spec: ServiceSpec): void => {
    if (state.get(spec.ref) === "done") return;
    if (state.get(spec.ref) === "open") throw new SignalError("invalid", "dependency_cycle");
    state.set(spec.ref, "open");
    if (spec.kind === "worker") {
      for (const { ref } of [...spec.policy.dependencies].sort((a, b) => byText(a.ref, b.ref))) {
        const next = known.get(ref);
        if (next) visit(next);
      }
    }
    state.set(spec.ref, "done");
    done.push(spec);
  };
  for (const spec of [...specs].sort((a, b) => byText(a.ref, b.ref))) visit(spec);
  return done;
}

const EXTERNAL_STATE = (probe: Probe | null, now: number, freshness: number): HealthState => {
  if (!probe || probe.status === null || now - probe.observedAt > freshness || probe.observedAt > now + MINUTE) return "unknown";
  if (probe.status >= 500 || probe.ready === false) return "unavailable";
  return probe.status < 400 && probe.ready === true ? "healthy" : "unknown";
};

/** Leaves out what may not be watched, before any read. The refused services are named, so nobody takes silence for health. */
export function watchable(scope: Scope, specs: readonly ServiceSpec[]): { readonly specs: readonly ServiceSpec[]; readonly refused: readonly string[] } {
  const allowed = specs.filter((s) => s.kind === "external" || permits(scope, s.ref, "analytics"));
  return { specs: allowed, refused: specs.filter((s) => !allowed.includes(s)).map((s) => s.ref).sort(byText) };
}

/** Everything that later steps may use. It reads through ports only, and each read is authorized first. */
export async function observe(scope: Scope, specs: readonly ServiceSpec[], ports: Ports, clock: Clock, budget: CallBudget, regions: ReadonlySet<string>): Promise<Snapshot> {
  for (const spec of specs) if (spec.kind === "worker") authorize(scope, spec.ref, "analytics");
  const now = clock.now();
  const end = Math.floor((now - TYPICAL_DELAY) / (5 * MINUTE)) * (5 * MINUTE);
  const window = { from: end - EVALUATION, to: end };
  const day = { from: end - DAY, to: end };
  let calls = 0, bytes = 0, retries = 0;
  const left = (): CallBudget => ({ ...budget, maxCalls: budget.maxCalls - calls, maxBytes: budget.maxBytes - bytes });
  const read = async (ref: string, id: TemplateId, period: Window): Promise<readonly Series[]> => {
    const { series, usage } = await query(scope, ref, id, period, ports.settings(id), ports.signals, clock, left());
    calls += usage.calls; bytes += usage.bytes; retries += usage.retries;
    return series;
  };
  const takeRead = (): boolean => {
    if (calls >= budget.maxCalls || clock.now() >= budget.deadline) return false;
    calls += 1;
    return true;
  };
  // One further read. It counts, and it fails closed when the budget is used up.
  const once = async <T>(work: () => Promise<T>, otherwise: T): Promise<T> => {
    if (!takeRead()) return otherwise;
    try { return await work(); } catch (error) {
      if (error instanceof SignalError) throw error;
      return otherwise;
    }
  };
  const missing = (ref: string): Unavailable => ({ ref, observedAt: now, unavailable: "budget_or_transport" });
  const services = new Map<string, ServiceFacts>();
  const states = new Map<string, HealthState>();
  const slow = new Map<string, Series>();
  for (const spec of ordered(specs)) {
    const probe = await once(() => ports.probe(spec.checkId), null);
    if (spec.kind === "external") {
      const state = EXTERNAL_STATE(probe, now, spec.freshnessMs);
      states.set(spec.ref, state);
      const evidence = { checkId: spec.checkId, status: probe?.status ?? null, ready: probe?.ready ?? null };
      const verdict: HealthVerdict = {
        ref: spec.ref, policy: "external", at: now, state, reasons: state === "healthy" ? [] : [`probe:${state}`], digest: "",
        checks: [{ name: "probe", result: state === "healthy" ? "ok" : state === "unavailable" ? "failed" : "unknown", reason: state, evidence }],
      };
      services.set(spec.ref, { spec, verdict, requests: null, errors: null, queue: null, deployment: null, usageAnomalies: null });
      continue;
    }
    const { policy, ref } = spec;
    const volume = await read(ref, "worker_volume", day);
    const requests = must(volume[0], "requests"), errors = must(volume[1], "errors");
    const duration = policy.latency ? (await read(ref, "worker_duration", window)).find((s) => s.statistic === "p99") : undefined;
    const queueRule = policy.queue;
    const queue = queueRule ? await once(() => queueReading(scope, queueRule.ref, ports.reads, now), missing(queueRule.ref)) : null;
    const deployment = await once(() => deploymentReading(scope, ref, ports.reads, now), missing(ref));
    const bindings = policy.bindings.length ? await once(() => ports.bindings(ref), missing(ref)) : null;
    const samples = await once(() => ports.usage(ref), null);
    const verdict = assessHealth(policy, {
      now, requests: slice(requests, window), errors: slice(errors, window), status: null,
      latency: duration ?? null,
      budgetRequests: requests, budgetErrors: errors, probe, queue, deployment, review: ports.review(ref), bindings, dependencies: states,
    });
    if (duration && verdict.checks.some((check) => check.name === "latency" && check.result === "degraded")) slow.set(ref, duration);
    states.set(ref, verdict.state);
    const hour = Math.floor(now / HOUR) * HOUR;
    services.set(ref, {
      spec, verdict, requests, errors, queue, deployment,
      usageAnomalies: samples && anomalies(samples, HOURLY, { from: hour - 3 * HOUR, to: hour }),
    });
  }
  const timeline = await collectTimeline(scope, { from: now - EVENT_PERIOD, to: now }, ports.events, now, regions, takeRead);
  // Read diagnostic CPU only after the primary signals and event streams have used their share of the budget.
  for (const [ref, duration] of slow) {
    const cpu = (await read(ref, "worker_cpu", window)).find((series) => series.statistic === "p99");
    services.set(ref, { ...must(services.get(ref), "worker_not_observed"), runtime: { window, cpu: runtimePeak(cpu), wall: runtimePeak(duration) } });
  }
  return { project: scope.project, env: scope.env, at: now, window, services, timeline, usage: { calls, bytes, retries } };
}

export function deploymentOf(facts: ServiceFacts | undefined): DeploymentReading | null {
  return facts?.deployment && isAvailable<DeploymentReading>(facts.deployment) ? facts.deployment : null;
}
