/**
 * What a specialist profile rests on: versions, calculation engines, datasets, evidence, evaluation and storage.
 *
 * The product repository owns the records of models and datasets. This module reads them, keeps their ids as they are
 * and never makes one up. What the owner has not recorded stays `missing`, and two records that disagree stay
 * `conflicting`. It can say what blocks a profile. It cannot approve one.
 */
import { compareText, digestOf } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import type { Judgement, ProvenanceRegister, UseRequest } from "./provenance.ts";

/** Place in the owner's repository, at the commit of the whole map. */
export interface RecordSource {
  readonly path: string;
  readonly pointer: string;
  readonly digest: string;
}
export type Evaluation = "passed" | "failed" | "inconclusive" | "not_run" | "blocked" | "studies_only" | "none";

export interface VersionRecord {
  readonly id: string;
  readonly source: RecordSource;
  /** Digest that another record of the owner gives for the same file. Null when there is none. */
  readonly expectedDigest: string | null;
  readonly engine: { readonly id: string; readonly path: string; /** Of the file at this commit. Null when it is missing. */ readonly digest: string | null; readonly expectedDigest: string | null } | null;
  /** Dataset ids as the owner wrote them. `none`: the owner says that no dataset is needed. Null: not recorded. */
  readonly datasets: readonly string[] | "none" | null;
  /** Set when the owner says that data is needed and does not name it. */
  readonly unnamedData?: string;
}
export interface EvidenceRecord {
  readonly id: string;
  /** Digest of the protocol, which fixes what was tested. */
  readonly digest: string;
  readonly outcome: Evaluation | "unread";
  /** The owner counts it as evidence for the definition. A study that ran and passed need not be. */
  readonly admitted: boolean;
}
export interface SpecialistProfile {
  /** The owner's id, unchanged. */
  readonly id: string;
  /** `original` has its own definition. Any other profile names the one it comes from and may not run on its own id. */
  readonly standing: "original" | "extension" | "proposal";
  readonly parent: string | null;
  readonly domain: string;
  readonly versions: readonly VersionRecord[];
  readonly evidence: readonly EvidenceRecord[];
  readonly evaluation: Evaluation;
  readonly owner: string | null;
  readonly withdrawnAt: string | null;
  readonly source: RecordSource;
}

export type RelationKind = "has_version" | "derived_from" | "calculated_by" | "needs_dataset" | "stored_in" | "supported_by" | "tested_by" | "evaluated_as" | "owned_by";
export interface Relation {
  readonly from: string;
  readonly kind: RelationKind;
  /** Null when the record that would name it is missing. */
  readonly to: string | null;
  readonly state: "recorded" | "missing" | "conflicting";
  /** Why it is missing or conflicting. On a recorded relation it is a remark. */
  readonly reason: string | null;
  readonly source: RecordSource;
}
export type ProfileProblem = "duplicate_id" | "parent_unknown" | "parent_missing" | "parent_cycle" | "parent_not_original" | "duplicate_version" | "withdrawn";

export interface SpecialistMap {
  readonly commit: string;
  readonly profiles: readonly SpecialistProfile[];
  readonly relations: readonly Relation[];
  readonly problems: readonly { readonly profile: string; readonly problem: ProfileProblem }[];
  readonly digest: string;
}

export function mapSpecialists(commit: string, input: readonly SpecialistProfile[], provenance?: { readonly register: ProvenanceRegister; readonly project: string }): SpecialistMap {
  if (!/^[0-9a-f]{40}$/u.test(commit)) throw new InventoryError("invalid", "a map needs a full commit");
  const profiles = [...input].sort((a, b) => compareText(a.id, b.id));
  const problems: SpecialistMap["problems"][number][] = [];
  const byId = new Map<string, SpecialistProfile>();
  const versions = new Map<string, number>();
  for (const { versions: declared } of profiles) for (const { id } of declared) versions.set(id, (versions.get(id) ?? 0) + 1);
  for (const profile of profiles) {
    if (byId.has(profile.id)) problems.push({ profile: profile.id, problem: "duplicate_id" });
    else byId.set(profile.id, profile);
  }
  const relations: Relation[] = [];
  for (const profile of profiles) {
    const report = (problem: ProfileProblem): void => void problems.push({ profile: profile.id, problem });
    const relate = (from: string, kind: RelationKind, to: string | null, source: RecordSource, conflict: string | null = null, missing: string | null = null, note: string | null = null): void => {
      relations.push({ from, kind, to, state: conflict !== null ? "conflicting" : missing !== null ? "missing" : "recorded", reason: conflict ?? missing ?? note, source });
    };
    if (profile.withdrawnAt !== null) report("withdrawn");
    if (profile.standing !== "original" || profile.parent !== null) {
      const parent = profile.parent === null ? undefined : byId.get(profile.parent);
      if (profile.standing === "original") report("parent_not_original");
      else if (profile.parent === null) { if (profile.standing === "extension") report("parent_missing"); }
      else if (parent === undefined) report("parent_unknown");
      else if (cyclic(profile, byId)) report("parent_cycle");
      if (profile.parent !== null) relate(profile.id, "derived_from", profile.parent, profile.source, null, parent === undefined ? "parent_unknown" : null);
    }
    if (profile.versions.some((item) => versions.get(item.id) !== 1)) report("duplicate_version");
    if (profile.versions.length === 0) relate(profile.id, "has_version", null, profile.source, null, "no_declared_version");
    for (const version of profile.versions) {
      relate(profile.id, "has_version", version.id, version.source, version.expectedDigest !== null && version.expectedDigest !== version.source.digest ? "declaration_digest_differs" : null, null, version.expectedDigest === null ? "declaration_digest_not_pinned" : null);
      const { engine } = version;
      // An empty list says neither which data is needed nor that none is.
      const datasets = version.datasets?.length === 0 ? null : version.datasets;
      if (engine === null) relate(version.id, "calculated_by", null, version.source, null, "engine_not_recorded");
      else relate(version.id, "calculated_by", engine.id, version.source, engine.digest !== null && engine.expectedDigest !== null && engine.digest !== engine.expectedDigest ? "engine_digest_differs" : null, engine.digest === null ? "engine_file_missing" : null, engine.expectedDigest === null ? "engine_digest_not_pinned" : null);
      if (datasets === null) relate(version.id, "needs_dataset", null, version.source, null, version.unnamedData === undefined ? "data_need_not_recorded" : "dataset_not_named");
      else if (datasets !== "none") for (const id of datasets) {
        relate(version.id, "needs_dataset", id, version.source);
        const places = provenance?.register.placesOf(id, provenance.project) ?? [];
        if (places.length === 0) relate(id, "stored_in", null, version.source, null, "storage_not_recorded");
        for (const ref of places) relate(id, "stored_in", ref, version.source);
      }
    }
    const supports = (item: EvidenceRecord): boolean => item.admitted && item.outcome === "passed";
    if (!profile.evidence.some(supports)) relate(profile.id, "supported_by", null, profile.source, null, "no_admitted_evidence");
    for (const item of profile.evidence) relate(profile.id, supports(item) ? "supported_by" : "tested_by", item.id, profile.source, null, null, supports(item) ? null : `${item.admitted ? "outcome" : "not_admitted"}_${item.outcome}`);
    relate(profile.id, "evaluated_as", profile.evaluation, profile.source);
    relate(profile.id, "owned_by", profile.owner, profile.source, null, profile.owner === null ? "owner_not_assigned" : null);
  }
  const body = { commit, profiles, relations, problems };
  return { ...body, digest: digestOf(body) };
}

export interface Readiness {
  /** `needs_review` means that nothing was found against it. A person decides. */
  readonly outcome: "blocked" | "needs_review";
  readonly blockers: readonly string[];
  readonly judgements: readonly Judgement[];
}

/** What stands in the way of using one version of a profile for one purpose now. */
export function readiness(map: SpecialistMap, register: ProvenanceRegister, profileId: string, versionId: string, request: Omit<UseRequest, "datasetId" | "specialist" | "revision">): Readiness {
  const matches = map.profiles.filter((item) => item.id === profileId);
  const [profile] = matches;
  // With two records under one name, `duplicate_version` blocks, so it does not matter which one is read here.
  const version = profile?.versions.find((item) => item.id === versionId);
  if (profile === undefined || version === undefined) return { outcome: "blocked", blockers: ["not_recorded"], judgements: [] };
  const blockers = new Set<string>(map.problems.filter((item) => item.profile === profileId).map((item) => item.problem));
  if (profile.standing !== "original") blockers.add("not_an_accepted_definition");
  if (profile.evaluation !== "passed") blockers.add(`evaluation_${profile.evaluation}`);
  const subjects = new Set([profileId, versionId]);
  // An unnamed owner or input is a reason to stop, not a detail: someone has to answer for the use.
  for (const { from, state, reason } of map.relations) if (subjects.has(from) && reason !== null && (state !== "recorded" || reason.endsWith("_not_pinned"))) blockers.add(reason);
  // One passed protocol does not cancel another that counts as evidence and did not pass.
  for (const item of profile.evidence) if (item.admitted && item.outcome !== "passed") blockers.add(`admitted_evidence_${item.outcome}`);
  const judgements = Array.isArray(version.datasets) ? version.datasets.map((datasetId) => register.judge({ ...request, datasetId, specialist: profileId })) : [];
  if (judgements.some((item) => item.outcome === "refused")) blockers.add("dataset_refused");
  return { outcome: blockers.size === 0 ? "needs_review" : "blocked", blockers: [...blockers].sort(compareText), judgements };
}

export type RecordType = "profile" | "version" | "engine" | "dataset" | "resource" | "evidence";
/** Types of both ends. An engine and a profile may carry the same id. */
const ENDS: Partial<Record<RelationKind, readonly [from: RecordType, to: RecordType]>> = {
  has_version: ["profile", "version"], derived_from: ["profile", "profile"], calculated_by: ["version", "engine"], needs_dataset: ["version", "dataset"], stored_in: ["dataset", "resource"],
  supported_by: ["profile", "evidence"], tested_by: ["profile", "evidence"],
};

/** Profiles that rest on a record, such as an engine, a dataset or a bucket. */
export function restingOn(map: SpecialistMap, type: RecordType, target: string): readonly string[] {
  const keyOf = (kind: RecordType, id: string): string => `${kind}|${id}`;
  const found = new Set([keyOf(type, target)]);
  // A Set visits items that are added during the walk. A parent takes its extensions with it.
  for (const current of found) {
    for (const { kind, from, to } of map.relations) {
      const ends = ENDS[kind];
      if (ends !== undefined && to !== null && keyOf(ends[1], to) === current) found.add(keyOf(ends[0], from));
    }
  }
  found.delete(keyOf(type, target));
  return [...found].filter((key) => key.startsWith("profile|")).map((key) => key.slice("profile|".length)).sort(compareText);
}

function cyclic(start: SpecialistProfile, byId: ReadonlyMap<string, SpecialistProfile>): boolean {
  const seen = new Set([start.id]);
  for (let at = start.parent; at !== null; at = byId.get(at)?.parent ?? null) {
    if (seen.has(at)) return true;
    seen.add(at);
  }
  return false;
}
