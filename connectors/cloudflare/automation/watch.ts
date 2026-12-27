/**
 * What one round could see: coverage, age of the data, dependencies and costs. Every number is a `Reading`, so "nobody
 * measured it" never turns into "nothing is wrong".
 */
import { byText } from "../metrics/basics.ts";
import { fleetCoverage, known, unavailable, unknown, type FleetCoverage, type Reading } from "../metrics/analytics.ts";
import { coverageOf, coverageRefused } from "../metrics/coverage.ts";
import type { HealthState } from "../metrics/health.ts";
import type { Snapshot } from "../incident/observe.ts";

export interface DependencyWatch {
  readonly ref: string;
  /** `not_observable`: it is declared, and this round had no reading of it. */
  readonly state: HealthState | "not_observable";
  readonly usedBy: readonly string[];
}

export interface Indicators {
  readonly coverage: FleetCoverage;
  /** Age of the oldest "newest value" among the services. One service without a value makes it unknown. */
  readonly oldestDataMs: Reading<number>;
  readonly dependencies: readonly DependencyWatch[];
  /** Buckets of usage far above the same hour of earlier days. */
  readonly costAnomalies: Reading<number>;
}

export function indicatorsOf(snapshot: Snapshot, refused: readonly string[], at: number): Indicators {
  const facts = [...snapshot.services.values()], workers = facts.filter((f) => f.spec.kind === "worker");
  const uses = workers.flatMap((f) => (f.spec.kind === "worker" ? f.spec.policy.dependencies.map((d) => ({ ref: d.ref, by: f.spec.ref })) : []));
  const newest = workers.map((f) => f.requests?.newest ?? null), usage = workers.map((f) => f.usageAnomalies);
  const oldest = !workers.length ? unavailable("nothing_observed") : newest.includes(null) || refused.length ? unknown("service_without_data") : known(at - Math.min(...newest.map((n) => n ?? at)));
  const found = usage.reduce((sum, u) => sum + (u?.found.length ?? 0), 0);
  // One finding is a finding, also when another service could not be read. "None" needs every service.
  const cost = found > 0 ? known(found) : !workers.length || usage.every((u) => u === null) ? unavailable("usage_not_read")
    : usage.some((u) => u === null || u.undecided > 0) || refused.length ? unknown("not_all_compared") : known(0);
  return {
    coverage: fleetCoverage([...facts.map((f) => f.spec.ref), ...refused], [...facts.map((f) => coverageOf(f, snapshot.timeline, at)), ...refused.map(coverageRefused)]),
    oldestDataMs: oldest, costAnomalies: cost,
    dependencies: [...new Set(uses.map((u) => u.ref))].sort(byText).map((ref) => ({
      ref, state: snapshot.services.get(ref)?.verdict.state ?? "not_observable", usedBy: [...new Set(uses.filter((u) => u.ref === ref).map((u) => u.by))].sort(byText),
    })),
  };
}
