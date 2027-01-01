/**
 * Compares the error share before and after a deployment, and looks at services that the deployment cannot have touched.
 * Trouble that also began there points to a common cause, so a rollback would be the wrong repair. It proves no cause.
 * A service that could not be measured may have the same trouble, so the finding is then `not_compared`.
 */
import { MINUTE, byText } from "../metrics/basics.ts";
import { pairedCountsProblem, shareInterval } from "../metrics/health.ts";
import { effectiveCount, slice } from "../metrics/query.ts";
import { deploymentOf, type ServiceFacts, type Snapshot } from "./observe.ts";

export type ImpactFinding = "rose_only_here" | "rose_elsewhere_too" | "rose_before" | "no_rise" | "not_compared" | "undetermined";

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

function share(facts: ServiceFacts, from: number, to: number): Share | "idle" | null {
  const { requests, errors } = facts;
  if (!requests || !errors || requests.state === "unavailable" || errors.state === "unavailable") return null;
  const width = requests.bucketMs;
  const window = { from: Math.ceil(from / width) * width, to: Math.floor(to / width) * width };
  if (window.to - window.from < LEAST_BUCKETS * width || window.from < Math.max(requests.window.from, errors.window.from) ||
    window.to > Math.min(requests.window.to, errors.window.to) || errors.bucketMs !== width) return null;
  const volume = slice(requests, window), failures = slice(errors, window);
  if (volume.coverageBps !== 10_000 || failures.coverageBps !== 10_000 || pairedCountsProblem(volume, failures)) return null;
  const inside = volume.points;
  if (inside.some((p) => p.value === null || p.sampleInterval === null) || failures.points.some((p) => p.value === null || p.sampleInterval === null)) return null;
  const asked = inside.reduce((sum, p) => sum + (p.value ?? 0), 0);
  if (asked === 0) return "idle";
  const failed = failures.points.reduce((sum, p) => sum + (p.value ?? 0), 0);

  const volumeCount = effectiveCount(inside.map((p) => ({ value: p.value ?? 0, interval: p.sampleInterval ?? 1 })));
  const failCount = effectiveCount(failures.points.map((p) => ({ value: p.value ?? 0, interval: p.sampleInterval ?? 1 })));
  const counted = failed === 0 ? volumeCount : Math.min(volumeCount, (failCount * asked) / failed);
  return shareInterval((failed / asked) * counted, counted);
}

/** `idle` had no requests before or after, so it can neither show nor rule out trouble. */
function rise(before: Share | "idle" | null, after: Share | "idle" | null, allowed: number): boolean | "idle" | null {
  if (before === null || after === null) return null;
  if (before === "idle" || after === "idle") return "idle";
  if (after.low > before.high) return true;
  return Math.max(before.high, after.high) <= allowed ? false : null;
}

function allowedErrors(facts: ServiceFacts): number {
  return facts.spec.kind === "worker" ? 10_000 - facts.spec.policy.availability.targetBps : 0;
}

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
  const deployments = (deploymentOf(facts)?.deployments ?? []).filter((d) => d.at <= snapshot.at);
  return deployments.filter((d) => d.at >= snapshot.at - RECENT).map((d): Impact => {
    const version = d.versions.length === 1 && d.versions[0]?.shareBps === 10_000 ? d.versions[0].version : null;
    if (version === null || deployments.some((other) => other !== d && Math.abs(other.at - d.at) < SPAN)) {
      return { ref, at: d.at, version, finding: "undetermined", elsewhere: [], established: false };
    }
    const before = share(facts, d.at - SPAN, d.at), allowed = allowedErrors(facts);
    const here = rise(before, share(facts, d.at, d.at + SPAN), allowed);
    const others = [...snapshot.services].filter(([name]) => !affected.has(name));
    const workers = others.filter(([, o]) => o.spec.kind === "worker").map(([name, o]) => [
      name, rise(share(o, d.at - SPAN, d.at), share(o, d.at, d.at + SPAN), allowedErrors(o)),
    ] as const);
    const services = others.filter(([name, o]) => o.spec.kind === "external" && needs.includes(name));
    const elsewhere = [...workers.filter(([, rose]) => rose === true), ...services.filter(([, o]) => o.verdict.state === "unavailable")].map(([name]) => name).sort(byText);
    const compared = workers.some(([, rose]) => rose === false) && workers.every(([, rose]) => rose !== null) && services.every(([, o]) => o.verdict.state !== "unknown");
    const finding: ImpactFinding = before !== null && before !== "idle" && before.low > allowed ? "rose_before" : here === null || here === "idle" ? "undetermined"
      : !here ? "no_rise" : elsewhere.length ? "rose_elsewhere_too" : compared ? "rose_only_here" : "not_compared";
    return { ref, at: d.at, version, finding, elsewhere, established: false };
  });
}
