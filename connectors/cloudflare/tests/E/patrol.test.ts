import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, SignalError } from "../../metrics/basics.ts";
import { CaseRegister } from "../../incident/case.ts";
import { Autonomy } from "../../automation/autonomy.ts";
import { Patrol, type PatrolParts, type PatrolRequest } from "../../automation/patrol.ts";
import { look } from "./evaluate.ts";
import { EACH, PATROL_CATEGORIES, generatePatrol } from "./patrol-cases.ts";
import { evaluatePatrol, hasPatrol, loadPatrol } from "./patrol-run.ts";
import { M, NOW, World, declaredOf, type CaseSpec } from "./world.ts";

/** Regression limits for invented worlds. One author wrote the worlds, the labels and the code, so nothing here is independent. */
for (const window of ["3", "4"]) {
  test(`shadow window ${window}`, { skip: hasPatrol(window) ? false : "not generated yet" }, async () => {
    const { scenarios, labels } = loadPatrol(window);
    assert.deepEqual({ scenarios, labels }, JSON.parse(JSON.stringify(generatePatrol(window))));
    assert.ok(scenarios.length >= 50 && PATROL_CATEGORIES.every((c) => scenarios.filter((s) => s.category === c).length === EACH));
    const { report, results } = await evaluatePatrol(window);
    assert.deepEqual([report["status"], report["qualifies"], report["independent"], report["effects"]], ["simulated", false, false, 0]);
    assert.deepEqual(results.flatMap((r) => (r.wrong.length ? [[r.id, r.wrong]] : [])), []);
    assert.equal((await evaluatePatrol(window)).report["results"], report["results"]);
  });
}

const spec: CaseSpec = { id: "p", category: "p", seed: 21, traffic: 20_000, sample: 1, faults: [{ kind: "release", ref: "worker-c", ago: 45, share: 3_000 }] };
function start(change: Partial<PatrolParts> = {}) {
  const autonomy = new Autonomy("r", "s", { consume: () => Promise.resolve(true), stands: () => Promise.resolve(true) });
  const patrol = new Patrol({ autonomy, register: new CaseRegister(), declared: () => declaredOf(spec), owner: "operations", repository: "example-owner/example-repo", actor: "agent-e", observer: "reader-b", blindRoundsBeforeHalt: 2, ...change });
  const at = (minutes: number, s: CaseSpec = spec, ended = false, more: Partial<PatrolRequest> = {}): PatrolRequest =>
    ({ at: NOW + minutes * M, look: async () => ({ snapshot: await look(new World(s, declaredOf(s), minutes * M, ended)), refused: [] }), jobs: null, ...more });
  return { autonomy, patrol, at };
}

test("a rollback waits while the release receipts cannot be read, and the draft says no change", async () => {
  const { patrol, at } = start();
  const [found] = (await patrol.round(at(0))).cases;
  assert.deepEqual([found?.cause, found?.proposal.state, found?.proposal.problems], ["release@worker-c", "refused", ["environment_on_hold"]]);
  assert.ok(found?.handoff?.body.includes("No change is proposed: proposal refused.") && !found.handoff.body.includes("set_version"));
  assert.ok(found?.handoff?.body.includes("Simulated data"));
});

test("an honest repair reaches a reviewer and nothing more", async () => {
  const { patrol, at } = start(), round = await patrol.round(at(0, spec, false, { jobs: [{ job: "j", state: "verified", reason: "r", damaged: null, open: false, steps: [{ ref: "worker-c", step: "promote", at: NOW - 48 * M, version: "v2" }], unresolved: [], recovers: null, from: NOW, to: NOW, head: null }] }));
  assert.deepEqual([round.cases[0]?.proposal, round.effects, round.cases[0]?.established], [{ state: "for_a_reviewer", problems: [] }, 0, false]);
  assert.ok(round.cases[0]?.handoff?.body.includes('"kind":"set_version"'));
});

test("the same news is told once, and again after some hours", async () => {
  const { patrol, at } = start();
  const told = async (minutes: number): Promise<string[]> => (await patrol.round(at(minutes))).escalations.map((e) => e.reason);
  assert.ok((await told(0)).includes("cause_release"));
  assert.deepEqual(await told(10), []);
  assert.deepEqual(await told(121), ["open_too_long"]);
  // By now the deployment is too long ago to be compared, so the cause is no longer named with the same words.
  assert.ok((await told(5 * 60)).length > 0);
});

test("two windows that overlap count once, and missing data starts the count again", async () => {
  const { patrol, at } = start(), blind: CaseSpec = { ...spec, missing: ["probe", "bindings"] };
  await patrol.round(at(0));
  const good = async (minutes: number, s = spec): Promise<unknown[]> => { const c = (await patrol.round(at(minutes, s, true))).cases[0]; return [c?.stage, c?.goodWindows]; };
  assert.deepEqual(await good(60), ["verifying", 1]);
  assert.deepEqual(await good(70), ["verifying", 1]);
  assert.deepEqual(await good(80, blind), ["unconfirmed", 0]);
  assert.deepEqual(await good(100), ["verifying", 1]);
  assert.deepEqual(await good(135), ["stable", 2]);
});

test("blind rounds, a failing reader and an old clock stop the patrol", async () => {
  const dark: CaseSpec = { ...spec, faults: ["worker-a", "worker-b", "worker-c"].map((ref) => ({ kind: "delay", ref, ago: 600 })) };
  const { patrol, at } = start();
  assert.equal((await patrol.round(at(0, dark))).state, "observed");
  const second = await patrol.round(at(10, dark));
  assert.deepEqual([second.state, second.cause], ["halted", "missing_signals"]);
  await assert.rejects(patrol.round(at(10)), (e: unknown) => e instanceof SignalError && e.reason === "round_not_later");
  let reads = 0;
  const after = await patrol.round({ ...at(20), look: () => { reads += 1; return Promise.reject(new Error("x")); } });
  assert.deepEqual([after.state, after.services, reads], ["halted", {}, 0]);
  const other = start();
  assert.equal((await other.patrol.round({ ...other.at(0), look: () => Promise.reject(new Error("secret text")) })).cause, "internal");
  assert.throws(() => start({ observer: "agent-e" }), (e: unknown) => e instanceof SignalError && e.reason === "observer_is_actor");
});

test("cases stay known through a halt that an operator ends", async () => {
  const { autonomy, patrol, at } = start();
  const [first] = (await patrol.round(at(0))).cases;
  autonomy.halt("operator", NOW + M);
  assert.equal((await patrol.round(at(10))).state, "halted");
  await autonomy.change({ reference: "d", operator: "operator-a", to: "observe", runbooks: "r", scope: "s", issuedAt: NOW + 2 * M, expiresAt: NOW + DAY }, NOW + HOUR / 4);
  const [again] = (await patrol.round(at(20))).cases;
  assert.deepEqual([again?.case, again?.handoff], [first?.case, null]);
});
