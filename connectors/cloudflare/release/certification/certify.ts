// Runs every rehearsal and writes evidence that is the same on every run. It cannot qualify anything: all of it is simulated.
import { digest, same } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import { SCENARIOS } from "./scenarios.ts";
import type { Scenario } from "./scenarios.ts";

export const REQUIRED = { deployment: 20, recovery: 10, authorization: 100 } as const;

export interface Evidence {
  readonly contract: "gefi.cloudflare.release-evidence.d1";
  readonly integration: "simulated";
  readonly qualifies: false;
  readonly statement: "rehearsals_passed" | "rehearsals_failed";
  readonly groups: JsonObject;
  readonly duplicateEffects: number;
  readonly commands: number;
  readonly reads: number;
  readonly scenarios: readonly { readonly id: string; readonly group: string; readonly passed: boolean; readonly expected: JsonObject; readonly observed: JsonObject; readonly receipts: Json }[];
  readonly readiness: { readonly statement: "not_ready"; readonly missing: readonly { readonly what: string; readonly status: "not_run" | "unavailable" }[] };
  readonly digest: string;
}

/** What no simulation can replace. The list is part of the evidence, so nobody can read the counts without it. */
const MISSING: Evidence["readiness"]["missing"] = [
  { what: "deployment and readback in an approved isolated lab", status: "not_run" },
  { what: "recovery measured on a hosted system", status: "not_run" },
  { what: "restore test of a real D1 backup", status: "not_run" },
  { what: "independent review of this revision", status: "not_run" },
  { what: "reviewed contracts, registry and transport of session A", status: "unavailable" },
  { what: "reviewed identities, policy and audit of session B", status: "unavailable" },
  { what: "reviewed inventory of session C", status: "unavailable" },
];

export function certify(scenarios: readonly Scenario[] = SCENARIOS): Evidence {
  let duplicateEffects = 0;
  let commands = 0;
  let reads = 0;
  const results = scenarios.map(({ id, group, expected, run }) => {
    let observed: JsonObject;
    let receipts: Json = [];
    try {
      const done = run();
      observed = done.observed;
      commands += done.world.cloud.commands;
      reads += done.world.cloud.reads;
      duplicateEffects += [...done.world.cloud.effects.values()].filter((count) => count > 1).length;
      receipts = done.world.jobs.map((job) => {
        const all = done.world.journal.read(job);
        return { job, head: all.at(-1)!.digest, path: all.map((item) => item.to).join(" ") };
      });
    } catch (error) {
      observed = { error: error instanceof Error ? error.message : "unknown" };
    }
    return { id, group, passed: same(expected, observed), expected, observed, receipts };
  });
  if (new Set(results.map((item) => item.id)).size !== results.length) throw new Error("two rehearsals share a name");
  const groups = Object.fromEntries([...new Set(results.map((item) => item.group))].map((group) => {
    const own = results.filter((item) => item.group === group);
    return [group, { required: (REQUIRED as Record<string, number>)[group] ?? 0, run: own.length, passed: own.filter((item) => item.passed).length }];
  }));
  const enough = Object.entries(REQUIRED).every(([group, count]) => (groups[group]?.run ?? 0) >= count);
  const body = {
    contract: "gefi.cloudflare.release-evidence.d1", integration: "simulated", qualifies: false,
    statement: enough && duplicateEffects === 0 && results.every((item) => item.passed) ? "rehearsals_passed" : "rehearsals_failed",
    groups, duplicateEffects, commands, reads, scenarios: results, readiness: { statement: "not_ready", missing: MISSING },
  } as const;
  return { ...body, digest: digest(body) };
}
