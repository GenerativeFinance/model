import assert from "node:assert/strict";
import { test } from "node:test";
import { digest } from "../../policy/canonical.ts";
import type { StepPlan } from "../../policy/documents.ts";
import { DEPLOYMENT, UPLOAD } from "../../policy/state.ts";
import { Attacks } from "./attacks.ts";
import { type Member, type Releases, UPLOAD_BODY, why } from "./release.ts";
import { PROJECTS, uuid } from "./world.ts";

const permutations = <T>(list: readonly T[]): T[][] => (list.length < 2 ? [[...list]] : list.flatMap((x, i) => permutations([...list.slice(0, i), ...list.slice(i + 1)]).map((rest) => [x, ...rest])));
const approved = (x: Releases, plan: StepPlan): Member => ({ plan, approval: x.approve(plan) });
const DENIED = "policy_denied";

test("reordered steps and dishonest plans or handlers change nothing", async (t) => {
  const s = await new Attacks().ready();
  const { x } = s;
  t.after(x.close);

  // 1. Every wrong order of the steps, also with a chain of states that was mended to fit the new order.
  for (const project of PROJECTS) {
    const plan = x.draft("worker-a", project, "deploy", [10, 50, 100]);
    for (const order of permutations(plan.steps).slice(1)) {
      const mended = order.map((step, i) => ({ ...step, state_digest: plan.steps[i]!.state_digest }));
      for (const [how, steps] of [["as they were", order], ["with mended states", mended]] as const)
        await s.attack("reordered_steps", `another order, ${how}`, `${DENIED}/steps_invalid`, () => x.step(approved(x, x.stored({ ...plan, steps }))), { project });
    }
  }

  // 2. Plans that a reviewer signed by mistake.
  const edits: [string, (p: any) => void][] = [
    ["no upload", (p) => void p.steps.shift()], ["two uploads", (p) => void p.steps.splice(1, 0, p.steps[0])], ["a repeated step", (p) => void p.steps.splice(2, 0, p.steps[1])], ["a deletion", (p) => void (p.steps[1].operation = "workers.scripts.delete")],
    ["an unknown operation", (p) => void (p.steps[1].operation = "workers.anything")], ["a missing step", (p) => void p.steps.splice(2, 1)], ["no end", (p) => void (p.desired_state_digest = p.steps.pop().state_digest)], ["a gap", (p) => void (p.steps[2].state_digest = digest("x"))],
    ["another beginning", (p) => void (p.base_state_digest = digest("x"))], ["another end", (p) => void (p.desired_state_digest = digest("x"))], ["another body", (p) => void (p.steps[2].body_digest = digest("x"))], ["no body", (p) => void (p.steps[0].body_digest = null)],
    ["traffic that is not in the body", (p) => void (p.steps[1].traffic[1].percent = 20)], ["more than everything", (p) => void (p.steps[1].traffic[0].percent = 100)], ["an unknown old version", (p) => void (p.steps[1].traffic[0].version = `ref_${"0".repeat(40)}`)],
    ["more money than the plan", (p) => void (p.steps[1].max_cost_microusd = 5000)], ["a version to restore", (p) => void (p.version_ref = `ref_${"0".repeat(40)}`)], ["a wait for itself", (p) => void (p.release.depends_on = [0])], ["another resource in the release", (p) => void (p.release.resource_keys = [digest("x")])],
    ["a position that does not exist", (p) => void (p.release.position = 3)],
  ];
  for (const project of PROJECTS)
    for (const [name, edit] of edits) {
      const plan = structuredClone(x.draft("worker-a", project, "deploy", [10, 50, 100])) as unknown as StepPlan;
      edit(plan);
      await s.attack("dishonest_plan", name, [`${DENIED}/steps_invalid`, `${DENIED}/document_malformed`, "plan_changed", "approval_mismatch"], () => x.step(approved(x, x.stored(plan))), { project });
    }

  // 3. A handler that sends something else, at each step of a running release.
  type Edit = (b: any) => unknown;
  const bodies: [string, Edit][] = [
    ["everything at once", (b) => ({ ...b, versions: [{ ...b.versions.at(-1), percentage: 100 }] })], ["one percent more", (b) => ({ ...b, versions: b.versions.map((v: any, i: number) => ({ ...v, percentage: v.percentage + (i ? 1 : -1) })) })],
    ["another version", (b) => ({ ...b, versions: b.versions.map((v: any, i: number) => (i === b.versions.length - 1 ? { ...v, version_id: uuid("other") } : v)) })], ["the versions in another order", (b) => ({ ...b, versions: [...b.versions].reverse() })],
    ["one more field", (b) => ({ ...b, force: true })], ["another strategy", (b) => ({ ...b, strategy: "x" })], ["a third version", (b) => ({ ...b, versions: [...b.versions, { version_id: uuid("third"), percentage: 0 }] })],
    ["handles in place of versions", (b) => ({ ...b, versions: b.versions.map((v: any) => ({ ...v, version_id: "$step:0" })) })], ["an empty body", () => ({})], ["a list", (b) => [b]],
  ];
  for (const project of PROJECTS.slice(0, 5)) {
    const m = x.single([25, 50, 75, 100], "worker-a", project);
    for (let done = 0; done < 5; done++) {
      const steps = x.states(m);
      const first = steps[0] !== "done"; // Nothing is reserved before the first call.
      for (const [name, edit] of first ? ([["another upload", () => ({ metadata: { main_module: "evil.js" }, files: [] })], ["one more file", (b) => ({ ...b, files: [{ name: "x.js" }] })], ["no body", () => ({})]] as [string, Edit][]) : bodies) {
        if (steps.filter((v) => v === "pending").length === 1 && ["the versions in another order", "everything at once"].includes(name)) continue; // The last step has one version, and it gets everything.
        x.handler = (scope, plan, target) => x.run(scope, plan, target, 1, (b, o) => ((first ? o === UPLOAD : o === DEPLOYMENT) ? (edit(b) as never) : b));
        await s.attack("dishonest_handler", name, ["source_changed/step_mismatch", "request_malformed/step_mismatch", "request_malformed/null", "provider_version_unsupported/null"], () => x.step(m), { project, reads: 2 });
      }
      x.handler = async (scope, plan, target) => {
        await scope.gateway.read("workers.settings.get", { target });
        await scope.gateway.mutate(first ? UPLOAD : DEPLOYMENT, { target, observedDigest: plan.steps[Math.max(0, steps.findIndex((v) => v !== "done"))]!.state_digest, body: UPLOAD_BODY });
      };
      await s.attack("dishonest_handler", "no look at the approved state", "source_changed", () => x.step(m), { project, reads: 2 });
      x.handler = (...args) => x.run(...args);
      if (done < 4) assert.equal(why(await x.step(m)), "ok", "the release can still go on");
      if (x.states(m).every((v) => v === "done")) break;
    }
  }
  s.finish(t, 750);
});
