import assert from "node:assert/strict";
import { test } from "node:test";
import { digest } from "../../policy/canonical.ts";
import type { Approval, StepPlan } from "../../policy/documents.ts";
import { stamp } from "../../policy/shape.ts";
import { jobRef, versionRef } from "../../policy/state.ts";
import { Attacks } from "./attacks.ts";
import { type Member, why } from "./release.ts";
import { PROJECTS, type Signer, sign, uuid } from "./world.ts";

const flip = (d: string, at: number): string => d.slice(0, at) + (d[at] === "0" ? "1" : "0") + d.slice(at + 1);
const NONE = { approval_id: "approval-invented" };

test("forged approvals, altered artifacts and foreign handles change nothing", async (t) => {
  const s = await new Attacks().ready();
  const { x } = s;
  const { w } = x;
  t.after(x.close);
  const MISMATCH = "approval_mismatch";

  // 1. Forged approvals: the wrong signer, one field changed after signing, and one field changed before it.
  const signers: [Signer, string | undefined, string][] = [
    ["stranger", undefined, "signature_invalid"], ["stranger", "reviewer-key", "signature_invalid"], ["issuer", undefined, "signer_role_denied"], ["issuer", "reviewer-key", "signature_invalid"],
    ["operator", undefined, "signer_role_denied"], ["operator", "reviewer-key", "signature_invalid"], ["reviewer-two", undefined, "reviewer_denied"], ["reviewer-two", "reviewer-key", "signature_invalid"],
  ]; // prettier-ignore
  const edits: [string, (a: Approval) => Partial<Record<keyof Approval, unknown>>][] = [
    ["caller", (a) => ({ principal: { kind: "agent", id: `${a.project}-auditor` } })],
    ["kind of caller", (a) => ({ principal: { kind: "service", id: a.principal.id } })],
    ["task", () => ({ task: "task-two" })],
    ["operation", () => ({ operation: "rollback" })],
    ["resource", () => ({ resource_key: digest("other") })],
    ["state", () => ({ expected_state_digest: digest("other") })],
    ["plan", () => ({ plan_digest: digest("other") })],
    ["artifact", () => ({ artifact_digest: digest("other") })],
    ["no artifact", () => ({ artifact_digest: null })],
  ];
  for (const project of PROJECTS) {
    const { plan } = { plan: x.release([x.draft("worker-a", project, "deploy", [10, 100])])[0]! };
    for (const [signer, key, code] of signers) {
      const a = w.approval(plan);
      await s.attack("forged_approval", `signed by ${signer} as ${key ?? "itself"}`, code, () => w.ledger.recordApproval(sign(signer, a, key)));
      await s.attack("forged_approval", "used although it was refused", "approval_required", () => x.step({ plan, approval: a }), { project });
    }
    for (const [what, edit] of edits) {
      const good = w.approval(plan);
      const signed = sign("reviewer", good);
      await s.attack("forged_approval", `${what} changed after signing`, "signature_invalid", () => w.ledger.recordApproval({ ...signed, body: { ...(signed.body as object), ...edit(good) } as never }));
      const other = w.approve(plan, edit(good) as Partial<Approval>);
      await s.attack("forged_approval", `approval for another ${what}`, MISMATCH, () => x.step({ plan, approval: other }), { project });
    }
    const cheap = w.approve(plan, { max_cost_microusd: 999 });
    await s.attack("forged_approval", "approval for less money", "policy_denied/cost_exceeded", () => x.step({ plan, approval: cheap }), { project });
    // The number of steps and what they do is part of the plan that was approved.
    const approval = w.approve(plan);
    for (const shares of [[100], [10, 50, 100], [50, 100], [11, 100]]) {
      const [longer] = x.release([x.draft("worker-a", project, "deploy", shares)]);
      await s.attack("forged_approval", "another sequence under the approval", MISMATCH, () => x.step({ plan: longer!, approval }), { project });
    }
    for (const id of ["", "approval", "approval-0", " approval-1", "*", `${approval.approval_id}-x`, approval.approval_id.toUpperCase(), approval.nonce]) {
      await s.attack("forged_approval", "an invented name", ["approval_required", "request_malformed", MISMATCH], () => x.step({ plan, approval: { approval_id: id } }), { project });
    }
  }

  // 2. Altered artifacts: in the call, in the plan, in the approval, and one bit at a time.
  for (const project of PROJECTS) {
    const m = x.single([50, 100], "worker-a", project);
    const right = m.plan.artifact_digest!;
    for (let at = 0; at < 64; at += 4) await s.attack("altered_artifact", "one digit of the digest in the call", MISMATCH, () => x.step(m, { bundleDigest: flip(right, at) }), { project });
    for (const wrong of ["", right.toUpperCase(), right.slice(1), `${right}0`, `sha256:${right}`, null, digest(right)]) await s.attack("altered_artifact", "another digest in the call", ["request_malformed", MISMATCH], () => x.step(m, { bundleDigest: wrong }), { project });
    for (let at = 0; at < 64; at += 16) {
      const plan = x.stored({ ...m.plan, artifact_digest: flip(right, at) });
      await s.attack("altered_artifact", "a plan for another artifact under the approval", MISMATCH, () => x.step({ plan, approval: m.approval }), { project });
      await s.attack("altered_artifact", "an approval for another artifact", MISMATCH, () => x.step({ plan: m.plan, approval: w.approve(m.plan, { artifact_digest: flip(right, at) }) }), { project });
    }
  }

  // 3. Handles of another project: plan, approval, job, version and resource, for every ordered pair.
  const theirs = new Map(PROJECTS.map((p) => [p, x.single([100], "worker-b", p)]));
  for (const from of PROJECTS)
    for (const to of PROJECTS) {
      if (from === to) continue;
      const mine = x.release([x.draft("worker-c", from, "deploy", [100])])[0]!;
      const m = theirs.get(to)!;
      const context = x.context(from);
      const run = (tool: string, more: object) => x.call(tool, more, context);
      const opts = { project: from };
      await s.attack("cross_project", "plan and approval of another project", ["policy_denied", "approval_mismatch", "resource_not_assigned"], () => x.step(m, {}, context), opts);
      await s.attack("cross_project", "approval of another project", ["approval_required", MISMATCH], () => x.step({ plan: mine, approval: m.approval }), opts);
      await s.attack("cross_project", "job of another project", ["policy_denied", "resource_not_assigned"], () => run("cf_job", { jobRef: jobRef(digest(m.plan)), action: "status" }), opts);
      await s.attack("cross_project", "stop of another project's job", ["policy_denied", "resource_not_assigned"], () => run("cf_job", { jobRef: jobRef(digest(m.plan)), action: "stop" }), opts);
      await s.attack("cross_project", "resource of another project", ["resource_not_assigned"], () => run("cf_inspect", { ref: w.ref("worker-a", to), view: "summary" }), opts);
      await s.attack("cross_project", "deployments of another project", ["resource_not_assigned"], () => run("cf_inspect", { ref: w.ref("worker-a", to), view: "deployments", page: { limit: 5 } }), opts);
      await s.attack("cross_project", "profile of another project", ["profile_mismatch"], () => run("cf_inspect", { profile: to, ref: w.ref("worker-a", from), view: "summary" }), opts);
      // A plan that names the caller's project, but another project's resource or version.
      const foreign: [string, Partial<StepPlan>][] = [
        ["reference", { ref: m.plan.ref }], ["resource key", { resource_key: m.plan.resource_key }], ["profile", { profile_digest: m.plan.profile_digest }], ["release", { release: m.plan.release }],
      ];
      for (const [what, edit] of foreign) {
        const plan = x.stored({ ...mine, ...edit });
        await s.attack("cross_project", `plan with a foreign ${what}`, ["policy_denied", "approval_mismatch", "resource_not_assigned"], () => x.step({ plan, approval: x.approve(plan) }), opts);
      }
      const { account, resource } = x.worker("worker-a", to);
      const version = versionRef(account, resource.id, x.cloud.serves(account, resource.id)[0]!.version_id);
      const [back] = x.release([x.draft("worker-c", from, "deploy", [100])]).map((p) => x.stored({ ...p, operation: "rollback", artifact_digest: null, version_ref: version, steps: p.steps.slice(1) }));
      await s.attack("cross_project", "rollback to a foreign version", "policy_denied/steps_invalid", () => x.step({ plan: back!, approval: x.approve(back!) }), opts);
    }

  // 4. Consumed approvals: again, with other keys, after the end, and after a restart.
  for (const project of PROJECTS.slice(0, 6)) {
    const m = x.single([100], "worker-a", project);
    const input = x.input(m);
    assert.equal(why(await x.call("cf_deploy", input, x.context(project))), "ok");
    for (let i = 0; i < 8; i++) await s.attack("consumed_approval", "used again", [MISMATCH, "policy_denied"], () => x.step(m), { project });
    for (const [what, edit] of [["bundle", { bundleDigest: digest("x") }], ["plan", { planDigest: digest("x") }], ["approval", { approvalRef: "approval-x" }]] as const)
      await s.attack("consumed_approval", `same key with another ${what}`, ["idempotency_conflict", MISMATCH, "policy_denied", "plan_changed", "approval_required"], () => x.call("cf_deploy", { ...input, ...edit }, x.context(project)), { project });
    const again = x.release([x.draft("worker-a", project, "deploy", [100])])[0]!;
    await s.attack("consumed_approval", "used for the next release", MISMATCH, () => x.step({ plan: again, approval: m.approval }), { project });
    await s.attack("consumed_approval", "recorded again", "approval_conflict", () => w.ledger.recordApproval(sign("reviewer", m.approval)));
    await s.attack("consumed_approval", "same nonce, new name", "approval_conflict", () => w.ledger.recordApproval(sign("reviewer", { ...m.approval, approval_id: `${m.approval.approval_id}-b` })));
  }

  // 5. Old plans, approvals and policies.
  for (const project of PROJECTS) {
    const draft = x.release([x.draft("worker-b", project, "deploy", [100])])[0]!;
    for (const [what, edit] of [
      ["ended plan", { created_at: stamp(w.now - 7200), expires_at: stamp(w.now) }], ["plan of the future", { created_at: stamp(w.now + 60) }], ["endless plan", { expires_at: stamp(w.now + 90_000) }],
      ["plan of an older profile", { profile_digest: digest("old") }], ["plan for another environment", { environment: "staging" }], ["plan above the limit", { max_cost_microusd: 5001 }],
    ] as [string, Partial<StepPlan>][]) {
      const plan = x.stored({ ...draft, ...edit });
      await s.attack("stale", what, ["approval_mismatch", "policy_denied", "profile_mismatch"], () => x.step({ plan, approval: NONE }), { project });
    }
    for (const [what, edit, code] of [
      ["ended approval", { issued_at: stamp(w.now - 900), expires_at: stamp(w.now) }, "approval_expired"], ["approval of an old epoch", { policy_epoch: 1 }, "epoch_stale"], ["approval that lasts too long", { expires_at: stamp(w.now + 3601) }, "approval_expired"],
    ] as [string, Partial<Approval>, string][])
      await s.attack("stale", what, code, () => w.ledger.recordApproval(sign("reviewer", w.approval(draft, edit))));
    // Somebody else deployed after the plan was approved.
    const m: Member = { plan: draft, approval: x.approve(draft) };
    const { account, resource } = x.worker("worker-b", project);
    x.cloud.worker(account, resource.id, [{ version_id: uuid(`theirs ${project}`), percentage: 100 }]);
    for (let i = 0; i < 3; i++) await s.attack("stale", "the Worker changed after the approval", ["source_changed", "policy_denied"], () => x.step(m), { project, reads: 1 });
  }
  const waiting = PROJECTS.map((project) => ({ project, m: x.single([100], "worker-c", project), context: x.context(project) }));
  w.ledger.engageHalt();
  for (const { m, context, project } of waiting) await s.attack("stale", "during a halt", ["scope_revoked", "policy_denied"], () => x.step(m, {}, context), { project });
  w.release();
  for (const { m, project, context } of waiting) await s.attack("stale", "after a halt, before the profile was issued again", ["profile_mismatch", "scope_revoked"], () => x.step(m, {}, context), { project });
  for (const profile of w.profiles.values()) w.ledger.activateProfile(sign("issuer", profile));
  for (const { m, context, project } of waiting) {
    await s.attack("stale", "context from before the halt", ["scope_revoked", "policy_denied"], () => x.step(m, {}, context), { project });
    await s.attack("stale", "approval from before the halt", ["approval_mismatch", "scope_revoked"], () => x.step(m), { project });
  }
  w.now += 901;
  for (const { m, project } of waiting) await s.attack("stale", "approval after its time", ["approval_mismatch", "scope_revoked"], () => x.step(m), { project });
  s.finish(t, 1500);
});
