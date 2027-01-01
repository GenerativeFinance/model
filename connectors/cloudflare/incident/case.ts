import { DAY, SignalError, digest, stamp } from "../metrics/basics.ts";
import { diagnose, type Diagnosis } from "./causes.ts";
import { deploymentOf, type RuntimeEvidence, type Snapshot } from "./observe.ts";
import { group, securityWindow, suppress, symptoms, type Alert, type Group } from "./symptoms.ts";

export interface CaseFile {
  readonly fingerprint: string;
  readonly project: string;
  readonly env: string;
  readonly at: number;
  /** `telemetry` means that the service may be fine and only the data is missing. */
  readonly disposition: "incident" | "telemetry" | "undetermined";
  readonly refs: readonly string[];
  readonly symptoms: Group["symptoms"];
  readonly diagnosis: Diagnosis;
  readonly timeline: readonly { readonly at: string; readonly what: string; readonly ref: string; readonly version?: string; readonly kind: "observation" }[];
  readonly gaps: Snapshot["timeline"]["gaps"];
  readonly runtime?: readonly { readonly ref: string; readonly evidence: RuntimeEvidence }[];
  readonly nextSteps: readonly string[];
  readonly evidence: string;
}

export interface Review {
  readonly cases: readonly CaseFile[];
  /** Alerts for which the measurements show nothing wrong, and alerts that cannot be tested. */
  readonly dismissed: readonly { readonly alert: string; readonly reason: "not_confirmed" }[];
  readonly untested: readonly { readonly alert: string; readonly reason: "evidence_missing" }[];
  readonly suppressed: number;
}

const MOST_LINES = 50;

function caseFile(snapshot: Snapshot, members: Group): CaseFile {
  const diagnosis = diagnose(snapshot, members);
  const only = members.symptoms.every((s) => s.kind === "telemetry_gap");
  const root = diagnosis.leading?.ref ?? members.refs[0] ?? "";
  const related = new Set(members.refs);
  for (const ref of members.refs) {
    const spec = snapshot.services.get(ref)?.spec;
    if (spec?.kind === "worker") for (const dependency of spec.policy.dependencies) related.add(dependency.ref);
  }
  const lines = [
    ...members.symptoms.flatMap((s) => (s.onset === null ? [] : [{ at: s.onset, what: `symptom_${s.kind}`, ref: s.ref, version: null }])),
    ...snapshot.timeline.entries.filter((e) => e.code !== "ok" && !e.skewed && e.observedTime <= snapshot.at && e.eventTime < snapshot.at && related.has(e.ref))
      .map((e) => ({ at: e.eventTime, what: `${e.category}_${e.code}`, ref: e.ref, version: e.version })),
  ].sort((a, b) => a.at - b.at);
  // The first of each run of equal lines says when it began. Repeats add nothing.
  const distinct = lines.filter((line, i) => i === 0 || lines[i - 1]?.what !== line.what || lines[i - 1]?.ref !== line.ref || lines[i - 1]?.version !== line.version);
  const steps = [diagnosis.leading, ...diagnosis.alternatives].flatMap((h) => (h && !h.ruledOut ? [`${h.nextStep}:${h.ref}`] : []));
  const reads = snapshot.timeline.gaps.flatMap((g) => (g.next ? [g.next] : []));
  const runtime = members.refs.flatMap((ref) => {
    const evidence = snapshot.services.get(ref)?.runtime;
    return evidence ? [{ ref, evidence }] : [];
  });
  const runtimeReads = runtime.map(({ ref }) => `compare_cpu_and_wall_latency:${ref}`);
  return {
    fingerprint: digest({ project: snapshot.project, env: snapshot.env, refs: members.refs, kinds: [...new Set(members.symptoms.map((s) => s.kind))].sort() }).slice(0, 32),
    project: snapshot.project, env: snapshot.env, at: snapshot.at,
    disposition: only ? (diagnosis.leading?.cause === "telemetry_delay" ? "telemetry" : "undetermined") : "incident",
    refs: [root, ...members.refs.filter((r) => r !== root)], symptoms: members.symptoms, diagnosis,
    timeline: distinct.slice(0, MOST_LINES).map((l) => ({ at: stamp(l.at), what: l.what, ref: l.ref, ...(l.version === null ? {} : { version: l.version }), kind: "observation" })),
    gaps: snapshot.timeline.gaps, ...(runtime.length ? { runtime } : {}), nextSteps: [...new Set([...steps.slice(0, 3), ...runtimeReads, ...reads])],
    evidence: digest({ timeline: snapshot.timeline.digest, deployments: [...related].sort().map((ref) => [ref, deploymentOf(snapshot.services.get(ref))]), verdicts: members.refs.map((r) => snapshot.services.get(r)?.verdict.digest ?? null), symptoms: members.symptoms.map((s) => s.digest), ...(runtime.length ? { runtime } : {}) }),
  };
}

export function review(snapshot: Snapshot, alerts: readonly Alert[] = []): Review {
  const { kept, suppressed } = suppress(alerts.filter((a) => snapshot.services.has(a.ref)));
  const cases = group(snapshot, symptoms(snapshot)).map((members) => caseFile(snapshot, members));
  const covered = new Set(cases.flatMap((c) => c.refs));
  const securityCovered = new Set(cases.flatMap((c) => c.symptoms.filter((s) => s.kind === "security_spike").map((s) => s.ref)));
  const open = kept.filter((a) => !(a.kind === "security_spike" ? securityCovered : covered).has(a.ref));
  const securityKnown = open.some((a) => a.kind === "security_spike") && securityWindow(snapshot) !== null;
  const healthy = (a: Alert): boolean => a.kind === "security_spike" ? securityKnown : snapshot.services.get(a.ref)?.verdict.state === "healthy";
  return {
    cases, suppressed,
    dismissed: open.filter(healthy).map((a) => ({ alert: a.id, reason: "not_confirmed" })),
    untested: open.filter((a) => !healthy(a)).map((a) => ({ alert: a.id, reason: "evidence_missing" })),
  };
}

export type CaseState = "open" | "closed";
export interface Entry {
  readonly fingerprint: string;
  file: CaseFile;
  state: CaseState;
  closedAt: number | null;
  reopened: number;
  seen: number;
}

const pairs = (file: CaseFile): Set<string> => new Set(file.symptoms.map((s) => `${s.ref}|${s.kind}`));

/** Remembers cases, so that a repeat joins its case and a return of closed trouble reopens it. */
export class CaseRegister {
  readonly #entries = new Map<string, Entry>();
  readonly #reopenFor: number;

  constructor(reopenFor = 7 * DAY) {
    this.#reopenFor = reopenFor;
  }

  /** Puts back what `entries` gave before a restart. */
  restore(entries: readonly Readonly<Entry>[]): void {
    if (this.#entries.size) throw new SignalError("conflict", "register_not_empty");
    for (const entry of entries) this.#entries.set(entry.fingerprint, { ...entry });
  }

  entries(): readonly Readonly<Entry>[] { return [...this.#entries.values()].map((e) => ({ ...e })); }

  /** Takes a case out of memory. It is not closed by this: trouble that comes back is a new case. */
  forget(fingerprint: string): void { this.#entries.delete(fingerprint); }

  /**
   * One shared symptom at the same resource makes it the same case. The supposed cause may change while a case is open,
   * and more symptoms may join it, so neither decides.
   */
  record(file: CaseFile): { readonly outcome: "new" | "repeated" | "reopened"; readonly fingerprint: string } {
    const mine = pairs(file);
    const same = [...this.#entries.values()].filter((e) => e.file.project === file.project && e.file.env === file.env && [...pairs(e.file)].some((x) => mine.has(x)));
    const known = same.find((e) => e.state === "open") ?? same.findLast((e) => e.closedAt !== null && file.at - e.closedAt <= this.#reopenFor);
    if (!known) {
      const fingerprint = this.#entries.has(file.fingerprint) ? digest({ again: file.fingerprint, at: file.at }).slice(0, 32) : file.fingerprint;
      this.#entries.set(fingerprint, { fingerprint, file, state: "open", closedAt: null, reopened: 0, seen: 1 });
      return { outcome: "new", fingerprint };
    }
    if (file.at < known.file.at || (known.closedAt !== null && file.at <= known.closedAt)) return { outcome: "repeated", fingerprint: known.fingerprint };
    const outcome = known.state === "open" ? "repeated" : "reopened";
    if (outcome === "reopened") known.reopened += 1;
    Object.assign(known, { file, state: "open", closedAt: null, seen: known.seen + 1 });
    return { outcome, fingerprint: known.fingerprint };
  }

  /** Only a person closes a case, and only with a confirmed recovery. */
  close(fingerprint: string, at: number, decision: { readonly by: string; readonly role: "person" | "agent"; readonly recovery: "recovered" | "not_recovered" | "unconfirmed" }): void {
    const known = this.#entries.get(fingerprint);
    if (!known || known.state !== "open") throw new SignalError("conflict", "case_not_open");
    if (decision.role !== "person") throw new SignalError("denied", "person_required");
    if (decision.recovery !== "recovered") throw new SignalError("denied", "recovery_not_confirmed");
    if (at < known.file.at) throw new SignalError("conflict", "closure_before_latest_evidence");
    known.state = "closed";
    known.closedAt = at;
  }

  get(fingerprint: string): Readonly<Entry> | undefined {
    return this.#entries.get(fingerprint);
  }
}
