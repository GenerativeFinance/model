import assert from "node:assert/strict";
import { test } from "node:test";
import { migrationTarget } from "../../changes/state/migrations.ts";
import { digest } from "../../plans/core.ts";
import type { JsonObject } from "../../plans/core.ts";
import { validatePlan } from "../../plans/validate.ts";
import { World } from "../../release/certification/world.ts";

const DATA = { dataRecoveryPlan: digest("data plan") };
const codes = (world: World, change: object): string[] =>
  validatePlan(world.plan([change as never], DATA), world.cloud, world.policy, world.now, world.preflights()).blockers.map((item) => item.code);
/** Three versions, newest first: n (serving), m, and the known good a1. */
function history(edit: (versions: any[]) => any[]): string[] {
  const world = new World();
  const old = world.cloud.versions("ref-a")[0]!;
  const all = [{ ...old, version: "ref-version-n" }, { ...old, version: "ref-version-m" }, old];
  world.cloud.versions = () => edit(all) as never;
  world.cloud.meddle("ref-a", { state: { ...(world.cloud.observe("ref-a")!.state as JsonObject), active: [{ version: "ref-version-n", percent: 100 }] } });
  return codes(world, { ref: "ref-a", kind: "worker", action: "rollback", desired: { worker: "worker-a", version: "ref-version-a1" } });
}

test("a rollback is refused while the version in use has no evidence, even if everything listed fits", () => {
  assert.deepEqual(history((all) => all), []);
  assert.deepEqual(history((all) => all.slice(1)), ["version_evidence_missing"], "the version in use is not listed");
  // What came between is not known then either: here it had another lifecycle, and nobody can see that.
  assert.deepEqual(history((all) => [{ ...all[1], lifecycleDigest: digest("x") }, all[2]]), ["lifecycle_incompatible", "version_evidence_missing"]);
});

test("a database whose migration history nobody read is unknown, not empty", () => {
  const unread = (change: (world: World) => object): string[] => {
    const world = new World({ applied: 0, rows: "" });
    const { applied: _, ...rest } = world.cloud.observe("ref-db")!.state as JsonObject;
    world.cloud.meddle("ref-db", { state: rest });
    return codes(world, change(world));
  };
  const target = (world: World): object => migrationTarget(world.journals["ref-db"]!, 0, 1)!;
  assert.deepEqual(unread((world) => ({ ref: "ref-db", kind: "d1_database", action: "migrate", desired: target(world), restore: world.restore(0) })), ["migration_state_unknown"]);
  assert.deepEqual(unread((world) => ({ ref: "ref-db", kind: "d1_database", action: "retire", desired: null, restore: world.restore(0), retention: world.retention("ref-db") })).filter((code) => code.startsWith("migration")), ["migration_state_unknown"]);
  const nothing = { databases: [{ ref: "ref-db", position: 0, journalDigest: digest("none") }] };
  assert.ok(unread((world) => world.deploy("worker-a", [100], nothing as never)).includes("migration_state_unknown"));
});
