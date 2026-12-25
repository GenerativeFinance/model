/**
 * The knowledge contracts of this repository, written from provenance records. Kept with the tests so that the library
 * stays free of GeFi's own names. Every record here is invented: no dataset, licence, person or decision is real.
 */
import { InventoryError } from "../../../inventory/errors.ts";
import { ProvenanceRegister, type DatasetRevision, type RightsRecord, type SpecialistRecord, type StorageFact } from "../../../inventory/provenance.ts";
import { sha256 } from "../../../inventory/canonical.ts";
import { refFor } from "../../../inventory/identity.ts";

/** `gefi.model.source-revision.v1`. The system is always `fixture`; the owner of the knowledge store sets a real one. */
export function sourceRevision(entry: DatasetRevision, freshUntil: string): Readonly<Record<string, unknown>> {
  if (!entry.datasetId.startsWith("synthetic-")) throw new InventoryError("denied", "only synthetic datasets may be written as fixtures");
  return {
    contract: "gefi.model.source-revision.v1", source_id: entry.datasetId, system: "fixture", alias: entry.datasetId, revision: entry.revision, content_sha256: entry.contentDigest,
    observed_at: entry.retrievedAt, fresh_until: freshUntil, registered_by: entry.recordedBy,
  };
}

/** `gefi.model.rights-decision.v1` */
export function rightsDecision(entry: RightsRecord): Readonly<Record<string, unknown>> {
  return {
    contract: "gefi.model.rights-decision.v1", source_id: entry.datasetId, revision: entry.revision, right: entry.right, decision: entry.decision, basis: entry.basis,
    basis_digest: entry.basisDigest, decided_by: entry.decidedBy, decided_at: entry.decidedAt, expires_at: entry.expiresAt,
  };
}

export const NOW = "2026-06-01T00:00:00Z";
export const YEAR = "2027-06-01T00:00:00Z";
export const BUCKET = refFor({ project: "demo-gefi", env: "demo", account: "acct-a", zone: null, kind: "r2_bucket", identity: "provider", id: "synthetic-bucket" });

export const dataset = (name: string, extra: Partial<DatasetRevision> = {}): DatasetRevision => ({
  datasetId: `synthetic-${name}`, revision: "r1", contentDigest: sha256(`synthetic:${name}:r1`), vintage: "2026-01-01T00:00:00Z", retrievedAt: "2026-01-02T00:00:00Z", recordedAt: "2026-01-02T00:00:00Z",
  recordedBy: "fixture-producer", jurisdictions: ["eu"], retainUntil: YEAR, transformations: [], projects: ["demo-gefi"], storedIn: [BUCKET], ...extra,
});
export const right = (name: string, kind: RightsRecord["right"], extra: Partial<RightsRecord> = {}): RightsRecord => ({
  datasetId: `synthetic-${name}`, revision: "r1", right: kind, decision: "granted", basis: "licence_review", basisDigest: sha256("synthetic review"), decidedBy: "fixture-officer",
  decidedAt: "2026-01-03T00:00:00Z", expiresAt: YEAR, ...extra,
});
export const specialist = (name: string, who: string, uses: SpecialistRecord["uses"], extra: Partial<SpecialistRecord> = {}): SpecialistRecord => ({
  datasetId: `synthetic-${name}`, revision: "r1", specialist: who, uses, decision: "approved", decidedBy: "fixture-reviewer", decidedAt: "2026-01-03T00:00:00Z", expiresAt: YEAR, ...extra,
});

export const PRESENT: StorageFact = { status: "present", jurisdiction: "eu" };
export const register = (storage: (ref: string) => StorageFact = () => PRESENT, now = NOW): ProvenanceRegister => new ProvenanceRegister({ clock: { now: () => Date.parse(now) }, storage });
