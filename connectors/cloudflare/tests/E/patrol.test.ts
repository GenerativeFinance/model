import assert from "node:assert/strict";
import { test } from "node:test";
import { DAY, HOUR, SignalError } from "../../metrics/basics.ts";
import { CaseRegister } from "../../incident/case.ts";
import { Autonomy } from "../../automation/autonomy.ts";
import { Patrol, type PatrolParts, type PatrolRequest } from "../../automation/patrol.ts";
import { look } from "./evaluate.ts";
import { EACH, PATROL_CATEGORIES, WATCH_CATEGORIES, generatePatrol } from "./patrol-cases.ts";
import { evaluatePatrol, hasPatrol, loadPatrol } from "./patrol-run.ts";
import { M, NOW, World, declaredOf, type CaseSpec } from "./world.ts";

/** Regression limits for invented worlds. One author wrote the worlds, the labels and the code, so nothing here is independent. */
for (const window of ["3", "4", "5", "6"]) {
  test(`shadow window ${window}`, { skip: hasPatrol(window) ? false : "not generated yet" }, async () => {
    const { scenarios, labels } = loadPatrol(window);
    assert.deepEqual({ scenarios, labels }, JSON.parse(JSON.stringify(generatePatrol(window))));
    assert.ok(scenarios.length >= 50 && (Number(window) < 5 ? PATROL_CATEGORIES : WATCH_CATEGORIES).every((c) => scenarios.filter((s) => s.category === c).length === EACH));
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
  // The log window has moved past the deployment, so losing attribution is new evidence.
  assert.deepEqual(await told(121), ["cause_not_determined", "open_too_long"]);
  assert.deepEqual(await told(4 * 60), []);
  assert.deepEqual(await told(5 * 60), []);
  assert.deepEqual(await told(361), ["cause_not_determined", "open_too_long"]);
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

test("a cause that is found later gives a new draft, and a case that falls apart keeps both parts", async () => {
  const { patrol, at } = start(), first = await patrol.round(at(0, { ...spec, missing: ["deployments"] })), second = await patrol.round(at(20)), third = await patrol.round(at(30));
  assert.deepEqual([first, second, third].map((r) => [r.cases[0]?.cause, r.cases[0]?.handoff !== null]), [[null, true], ["release@worker-c", true], ["release@worker-c", false]]);
  const one = new CaseRegister();
  one.record = () => ({ outcome: "repeated", fingerprint: "joined" });
  const both = start({ register: one }), twice: CaseSpec = { ...spec, faults: [...spec.faults, { kind: "dependency", ref: "bank-a", ago: 80, share: 3_000 }] };
  const split = await both.patrol.round(both.at(0, twice));
  assert.deepEqual([split.cases.length, new Set(split.cases.map((c) => c.case)).size, new Set(split.cases.flatMap((c) => c.refs)).size], [2, 2, 3]);
});

test("what is told depends on the stage, the claim and the proposal", async () => {
  const calm: CaseSpec = { ...spec, faults: [] };
  const quiet = start();
  const well = await quiet.patrol.round(quiet.at(0, calm));
  assert.deepEqual([well.services["worker-a"], well.services["worker-c"], well.escalations, well.cases], ["healthy", "healthy", [], []]);
  const { patrol, at } = start({ blindRoundsBeforeHalt: 9 }), told = async (request: PatrolRequest): Promise<string[]> => (await patrol.round(request)).escalations.map((e) => `${e.to}:${e.reason}`);
  assert.deepEqual(await told(at(0)), ["operations:proposal_environment_on_hold", "release_owner:cause_release"]);
  const { case: name } = (await patrol.round(at(5))).cases[0]!;
  // Too early to judge a claimed repair, and a claim about another case says nothing here.
  assert.deepEqual(await told(at(20, spec, false, { claims: [{ case: name, by: "person", at: NOW + 15 * M }, { case: "other", by: "person", at: NOW - HOUR }] })), []);
  assert.deepEqual(await told(at(55, spec, false, { claims: [{ case: name, by: "person", at: NOW }] })), ["operations:claimed_repair_did_not_help"]);
  assert.deepEqual(await told(at(115, spec, true)), []);
  assert.deepEqual(await told(at(120, { ...spec, missing: ["probe", "bindings"] }, true)), ["operations:dependency_not_observable", "operations:recovery_in_doubt", "operations:dependency_not_observable", "operations:dependency_not_observable"]);
  assert.deepEqual(await told(at(125, { ...spec, missing: ["probe", "bindings"] }, true)), []);
  assert.deepEqual(await told(at(150, spec, true)), []);
  assert.deepEqual(await told(at(185, spec, true)), ["operations:person_may_close"]);
});

test("a rollback is held back when errors rose elsewhere at the same time", async () => {
  const receipts: PatrolRequest["jobs"] = [{ job: "j", state: "verified", reason: "r", damaged: null, open: false, steps: [{ ref: "worker-c", step: "promote", at: NOW - 48 * M, version: "v2" }], unresolved: [], recovers: null, from: NOW, to: NOW, head: null }];
  const wide: CaseSpec = { ...spec, faults: [...spec.faults, { kind: "permission", ref: "worker-a", ago: 45, share: 3_000 }] };
  const { patrol, at } = start(), found = (await patrol.round(at(0, wide, false, { jobs: receipts }))).cases.find((c) => c.refs.includes("worker-c"));
  assert.deepEqual([found?.cause, found?.proposal], ["release@worker-c", { state: "refused", problems: ["rise_not_tied_to_deployment"] }]);
  assert.ok(found?.handoff && !found.handoff.body.includes("set_version"));
});
