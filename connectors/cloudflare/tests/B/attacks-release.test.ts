import assert from "node:assert/strict";
import { test } from "node:test";
import { digest } from "../../policy/canonical.ts";
import type { StepPlan } from "../../policy/documents.ts";
import { jobRef, UPLOAD, versionRef } from "../../policy/state.ts";
import { Attacks } from "./attacks.ts";
import { type Member, type Releases, why } from "./release.ts";
import { PROJECTS, uuid } from "./world.ts";

const permutations = <T>(list: readonly T[]): T[][] => (list.length < 2 ? [[...list]] : list.flatMap((x, i) => permutations([...list.slice(0, i), ...list.slice(i + 1)]).map((rest) => [x, ...rest])));
const approved = (x: Releases, plan: StepPlan): Member => ({ plan, approval: x.approve(plan) });
const DENIED = "policy_denied";

test("unauthorized rollbacks, partial releases, repeats and crowds change nothing", async (t) => {
  const s = await new Attacks().ready();
  const { x } = s;
  t.after(x.close);
  const look = async (project: string, ...aliases: string[]): Promise<void> => { for (const alias of aliases) assert.equal(why(await x.see(alias, project)), "ok"); };

  for (const project of PROJECTS) {
    // 1. Rollbacks that nobody approved, or that restore something else.
    const m = x.single([100], "worker-a", project);
    const old = x.serving("worker-a", project)[0]!.version;
    assert.equal(why(await x.step(m)), "ok");
    const now = x.serving("worker-a", project)[0]!.version;
    const other = x.serving("worker-b", project)[0]!.version;
    const [plan] = x.release([x.draft("worker-a", project, "rollback", [100], old)]) as [StepPlan];
    const good = approved(x, plan);
    const opts = { project };
    await s.attack("rollback", "with the approval of the deployment", "approval_mismatch", () => x.step({ plan, approval: m.approval }), opts);
    await s.attack("rollback", "with an invented approval", "approval_required", () => x.step({ plan, approval: { approval_id: "approval-x" } }), opts);
    for (const [name, version] of [["the version that serves now", now], ["the version of another Worker", other], ["an invented version", `ref_${"1".repeat(40)}`], ["a raw identifier", uuid("x")], ["a placeholder", "$step:0"]] as const) {
      await s.attack("rollback", `a call for ${name}`, ["approval_mismatch", "request_malformed"], () => x.step(good, { versionRef: version }), opts);
      if (name === "the version that serves now" || name === "a raw identifier" || name === "a placeholder") continue;
      const wrong = x.stored({ ...plan, version_ref: version });
      await s.attack("rollback", `a plan for ${name}`, `${DENIED}/steps_invalid`, () => x.step(approved(x, wrong)), opts);
    }
    const context = x.context(project);
    for (const [tool, more] of [["cf_deploy", { bundleDigest: digest("artifact") }], ["cf_apply", {}]] as const)
      await s.attack("rollback", `through ${tool}`, [DENIED, "approval_mismatch"], () => x.call(tool, { ...x.input({ ...good, plan: { ...good.plan, operation: "update" } }), planDigest: digest(plan), ...more }, context), opts);
    const { account, resource } = x.worker("worker-a", project);
    x.handler = (scope, p, target) => x.run(scope, p, target, 1, (b: any) => ({ ...b, versions: [{ version_id: x.cloud.serves(account, resource.id)[0]!.version_id, percentage: 100 }] }) as never);
    await s.attack("rollback", "a handler that restores another version", "source_changed/step_mismatch", () => x.step(good), { ...opts, reads: 1 });
    x.handler = (...args) => x.run(...args);
    assert.equal(why(await x.step(good)), "ok");
    assert.equal(versionRef(account, resource.id, x.cloud.serves(account, resource.id)[0]!.version_id), old);
    for (let i = 0; i < 4; i++) await s.attack("rollback", "a second time", ["approval_mismatch", DENIED], () => x.step(good), opts);

    // 2. A release of three Workers: anything but all of it, in its order, with fresh observations.
    const parts = x.release(["worker-a", "worker-b", "worker-c"].map((alias) => x.draft(alias, project, "deploy", [50, 100]))).map((p) => approved(x, p));
    const reserve = (list: readonly { plan: StepPlan; approval: { approval_id: string } }[]) => () => void x.authority.reserveRelease(x.context(project), list.map((p) => ({ plan: p.plan, approvalRef: p.approval.approval_id })));
    const [a, b, c] = parts as [Member, Member, Member];
    await look(project, "worker-a", "worker-b");
    await s.attack("partial_release", "one Worker was not looked at", ["observation_missing"], reserve(parts), opts);
    await look(project, "worker-c");
    for (const list of [[a], [b], [c], [a, b], [a, c], [b, c], ...permutations(parts).slice(1), [a, a, b], [a, b, b], [a, b, c, c]]) await s.attack("partial_release", "another set or order", ["release_mismatch", "approval_mismatch"], reserve(list), opts);
    for (let i = 0; i < 3; i++) {
      await s.attack("partial_release", "one approval is missing", "approval_required", reserve(parts.map((p, k) => (k === i ? { ...p, approval: { approval_id: "approval-x" } } : p))), opts);
      await s.attack("partial_release", "one approval belongs to another part", "approval_mismatch", reserve(parts.map((p, k) => (k === i ? { ...p, approval: parts[(i + 1) % 3]!.approval } : p))), opts);
      await s.attack("partial_release", "one step before the reservation", `${DENIED}/release_not_reserved`, () => x.step(parts[i]!), opts);
    }
    reserve(parts)();
    await s.attack("partial_release", "reserved twice", ["approval_consumed", "release_mismatch"], reserve(parts), opts);
    for (const [turn, done] of parts.entries())
      for (let step = 0; step < 2; step++) {
        for (const later of parts.slice(turn + 1)) await s.attack("reordered_release", "a Worker before its turn", `${DENIED}/dependency_incomplete`, () => x.step(later), opts);
        for (const earlier of parts.slice(0, turn)) await s.attack("reordered_release", "a Worker that is done", ["approval_mismatch", DENIED], () => x.step(earlier), opts);
        const rival = x.single([100], "worker-a", project);
        await s.attack("reordered_release", "another release at the same time", `${DENIED}/environment_busy`, () => x.step(rival), opts);
        assert.equal(why(await x.step(done)), "ok");
      }

    // 3. Crowds: one step, one approval, one environment.
    const crowd = x.single([50, 100], "worker-b", project);
    await s.crowd("concurrent", "the first step", 12, 1, 2, () => x.step(crowd));
    await s.crowd("concurrent", "the last step", 12, 1, 1, () => x.step(crowd));
    await s.crowd("concurrent", "a finished release", 6, 0, 0, () => x.step(crowd));
    const rivals = ["worker-a", "worker-b", "worker-c"].map((alias) => x.single([100], alias, project));
    await s.crowd("concurrent", "three releases for one environment", 9, 1, 2, (i) => x.step(rivals[i % 3]!));

    // 4. A release that was stopped or whose answer was lost. No repeat reaches the provider with a change.
    const gone = x.single([50, 100], "worker-c", project);
    x.cloud.fault = (r, apply) => { if (r.operationId !== UPLOAD) return undefined; apply(); x.cloud.effects.pop(); throw new Error("connection lost"); };
    await s.attack("unknown_outcome", "the answer is lost", "mutation_outcome_unknown", () => x.step(gone), { ...opts, reads: 2 });
    x.cloud.fault = null;
    for (let i = 0; i < 4; i++) await s.attack("unknown_outcome", "sent again", [DENIED, "approval_mismatch"], () => x.step(gone), opts);
    await s.attack("unknown_outcome", "a new release meanwhile", [DENIED], () => x.step(x.single([100], "worker-c", project)), opts);
    assert.equal(why(await x.call("cf_job", { jobRef: jobRef(digest(gone.plan)), action: "stop" }, context)), "ok");
    await s.attack("unknown_outcome", "a stop does not make it known", [DENIED, "approval_mismatch"], () => x.step(gone), opts);
  }
  s.finish(t, 700);
});
