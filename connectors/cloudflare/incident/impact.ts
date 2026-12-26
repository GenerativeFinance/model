/**
 * Compares the error share before and after a deployment, and looks at services that the deployment cannot have touched.
 * Trouble that also began there points to a common cause, so a rollback would be the wrong repair. It proves no cause.
 */
import { MINUTE, byText } from "../metrics/basics.ts";
import { shareInterval } from "../metrics/health.ts";
import { effectiveCount } from "../metrics/query.ts";
import { deploymentOf, type ServiceFacts, type Snapshot } from "./observe.ts";

export type ImpactFinding = "rose_only_here" | "rose_elsewhere_too" | "rose_before" | "no_rise" | "undetermined";

export interface Impact {
  readonly ref: string;
  readonly at: number;
  readonly version: string | null;
  readonly finding: ImpactFinding;
  readonly elsewhere: readonly string[];
  readonly established: false;
}

const SPAN = 30 * MINUTE, LEAST_BUCKETS = 2, RECENT = 120 * MINUTE;
interface Share { readonly low: number; readonly high: number }

function share(facts: ServiceFacts, from: number, to: number): Share | null {
  const { requests, errors } = facts;
  if (!requests || !errors || requests.state === "unavailable" || errors.state === "unavailable") return null;
  const inside = requests.points.filter((p) => p.from >= from && p.to <= to && p.value !== null);
  if (new Set(inside.map((p) => p.from)).size < LEAST_BUCKETS || inside.some((p) => p.sampleInterval === null)) return null;
  const asked = inside.reduce((sum, p) => sum + (p.value ?? 0), 0);
  if (asked === 0) return null;
  const failed = errors.points.filter((p) => p.from >= from && p.to <= to).reduce((sum, p) => sum + (p.value ?? 0), 0);
  const counted = effectiveCount(inside.map((p) => ({ value: p.value ?? 0, interval: p.sampleInterval ?? 1 })));
  return shareInterval((failed / asked) * counted, counted);
}

const rise = (facts: ServiceFacts, at: number): boolean | null => {
  const before = share(facts, at - SPAN, at), after = share(facts, at, at + SPAN);
  return before && after ? after.low > before.high : null;
};

/** Everything that depends on `ref`, directly or through others. Its errors are a consequence, not a comparison. */
function dependents(snapshot: Snapshot, ref: string): Set<string> {
  const out = new Set([ref]);
  for (let grew = true; grew;) {
    grew = false;
    for (const [name, { spec }] of snapshot.services) {
      if (!out.has(name) && spec.kind === "worker" && spec.policy.dependencies.some((d) => out.has(d.ref))) { out.add(name); grew = true; }
    }
  }
  return out;
}

export function deploymentImpact(snapshot: Snapshot, ref: string): Impact[] {
  const facts = snapshot.services.get(ref), affected = dependents(snapshot, ref);
  if (!facts || facts.spec.kind !== "worker") return [];
  const needs = facts.spec.policy.dependencies.map((d) => d.ref);
  return (deploymentOf(facts)?.deployments ?? []).filter((d) => d.at >= snapshot.at - RECENT).map((d): Impact => {
    const here = rise(facts, d.at), allowed = 10_000 - (facts.spec.kind === "worker" ? facts.spec.policy.availability.targetBps : 0);
    const before = share(facts, d.at - SPAN, d.at);
    const elsewhere = [...snapshot.services].filter(([name, other]) => !affected.has(name)
      && (other.spec.kind === "external" ? needs.includes(name) && other.verdict.state === "unavailable" : rise(other, d.at) === true)).map(([name]) => name).sort(byText);
    const finding: ImpactFinding = here === null ? "undetermined" : before !== null && before.low > allowed ? "rose_before" : !here ? "no_rise" : elsewhere.length ? "rose_elsewhere_too" : "rose_only_here";
    return { ref, at: d.at, version: d.versions[0]?.version ?? null, finding, elsewhere, established: false };
  });
}
