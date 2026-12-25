/** Writes the synthetic crosswalk: `node tests/C/gefi/crosswalk.ts > tests/C/gefi/crosswalk.synthetic.json`. */
import { fileURLToPath } from "node:url";
import type { DatasetRevision, RightsRecord, SpecialistRecord, StorageFact, UseRequest } from "../../../inventory/provenance.ts";
import { BUCKET, dataset, NOW, register, right, specialist } from "./admission.ts";

export interface Crosswalk {
  readonly contract: "gefi.cloudflare.crosswalk-fixture.v1";
  readonly synthetic: true;
  readonly now: string;
  readonly resources: readonly ({ readonly ref: string } & StorageFact)[];
  readonly datasets: readonly DatasetRevision[];
  readonly rights: readonly RightsRecord[];
  readonly approvals: readonly SpecialistRecord[];
  readonly cases: readonly { readonly request: UseRequest; readonly outcome: string; readonly codes: readonly string[]; readonly revision: string | null }[];
}
type Records = Omit<Crosswalk, "cases" | "contract" | "synthetic">;

/** Asks the register about every request. The fixture holds the answers, so another implementation can compare its own. */
export function answer(records: Records, requests: readonly UseRequest[]): Crosswalk["cases"] {
  const facts = new Map(records.resources.map(({ ref, ...fact }) => [ref, fact]));
  const log = register((ref) => facts.get(ref) ?? { status: "unknown", jurisdiction: null }, records.now);
  for (const item of records.datasets) log.add(item);
  for (const item of records.rights) log.decide(item);
  for (const item of records.approvals) log.approve(item);
  return requests.map((request) => {
    const { outcome, refusals, revision } = log.judge(request);
    return { request, outcome, codes: refusals.map((item) => item.code), revision: revision?.revision ?? null };
  });
}

export function crosswalk(): Crosswalk {
  const inputs = [{ datasetId: "synthetic-prices", revision: "r1" }, { datasetId: "synthetic-calendar", revision: "r1" }];
  const later = { retrievedAt: "2026-02-01T00:00:00Z", recordedAt: "2026-02-01T00:00:00Z" };
  const kinds = ["storage", "index", "rag"] as const;
  const records: Records = {
    now: NOW, resources: [{ ref: BUCKET, status: "present", jurisdiction: "eu" }],
    datasets: [
      dataset("prices"), dataset("calendar", { jurisdictions: "any" }), dataset("unreviewed"), dataset("other-team", { projects: ["demo-other"] }),
      dataset("features", { ...later, transformations: [{ id: "join-calendar", version: "1.0.0", codeDigest: "b".repeat(64), inputs }] }),
      dataset("prices", { revision: "r2", contentDigest: "c".repeat(64), vintage: "2026-03-01T00:00:00Z", retrievedAt: "2026-03-02T00:00:00Z", recordedAt: "2026-03-02T00:00:00Z" }),
    ],
    rights: ["prices", "calendar", "features"].flatMap((name) => kinds.map((kind) => right(name, kind))),
    approvals: ["prices", "calendar", "features"].map((name) => specialist(name, "synthetic-specialist", ["retrieval"])),
  };
  const ask = (name: string, extra: Partial<UseRequest> = {}): UseRequest => ({ datasetId: `synthetic-${name}`, use: "retrieval", project: "demo-gefi", specialist: "synthetic-specialist", jurisdiction: "eu", ...extra });
  const cutoff = "2026-02-15T00:00:00Z";
  const requests = [
    ask("prices", { cutoff }), ask("prices"), ask("prices", { cutoff: "2025-12-31T00:00:00Z" }), ask("prices", { cutoff, use: "training" }), ask("prices", { cutoff, use: "redistribution" }),
    ask("prices", { cutoff, jurisdiction: "us" }), ask("prices", { cutoff, specialist: "synthetic-other" }), ask("features"), ask("features", { use: "training" }), ask("unreviewed"), ask("other-team"), ask("missing"),
  ];
  return { contract: "gefi.cloudflare.crosswalk-fixture.v1", synthetic: true, ...records, cases: answer(records, requests) };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) console.log(JSON.stringify(crosswalk(), null, 1));
