// One file from the request of an agent to the last receipt: an MCP request comes in, and every digest on the way to the
// provider and back is compared with the one before it. integration: mock
import assert from "node:assert/strict";
import { test } from "node:test";
import { digest } from "../../plans/core.ts";
import { Journal } from "../../release/journal.ts";
import { versionRef } from "../../release/live.ts";
import { bodyDigest, deploymentBody, servingDigest } from "../../policy/state.ts";
import type { Part } from "../../release/connector.ts";
import { stack } from "./stack.ts";

test("every link from the MCP request to the final audit receipt holds", async (t) => {
  const s = stack();
  const ask = await s.client();
  const { result: listed } = await ask("tools/list");
  const names = listed.tools.map((tool: { name: string }) => tool.name);
  for (const name of ["cf_plan", "cf_validate", "cf_apply", "cf_deploy", "cf_rollback", "cf_job"]) assert.ok(names.includes(name), name);
  let n = 0;
  const audits: string[] = [];
  const call = async (name: string, more: object): Promise<any> => {
    const requestId = `00000000-0000-4000-9000-${String(++n).padStart(12, "0")}`;
    const { result } = await ask("tools/call", { name, arguments: { requestId, profile: "demo-gefi", env: "dev", version: 1, deadlineMs: 5000, ...more } });
    const answer = result.structuredContent;
    assert.equal(result.isError ?? false, false, JSON.stringify(answer));
    assert.deepEqual([answer.requestId, answer.integration], [requestId, "mock"]);
    audits.push(answer.auditId);
    return answer;
  };

  // The agent plans and validates. Nothing is approved yet, and nothing was sent.
  const parts: Part[] = [];
  for (const line of s.book.draft(s.request(s.releaseOf([10, 100])), 7200, s.extras)) {
    const { data } = await call("cf_plan", line);
    assert.equal((await call("cf_validate", { planDigest: data.planDigest })).data.valid, true);
    parts.push({ planDigest: data.planDigest, ref: line.ref, bundleDigest: String(s.book.document(data.planDigest)!["artifact_digest"]), jobRef: "" });
  }
  assert.deepEqual(s.calls, []);

  // A person approves each document. The host reserves the release.
  const approvals = parts.map((part) => s.approve(part, 3600));
  await s.reserve(parts[0]!);
  const jobs: string[] = [];
  for (const [index, part] of parts.entries()) {
    for (const step of [1, 2]) {
      const { data } = await call("cf_deploy", { planDigest: part.planDigest, bundleDigest: part.bundleDigest, approvalRef: approvals[index]!, idempotencyKey: `key-${step}-${part.planDigest.slice(0, 32)}` });
      if (step === 1) jobs.push(data.jobRef);
      assert.equal(await s.healthy(part), "match");
    }
  }
  const { data: job } = await call("cf_job", { jobRef: jobs[0], action: "status" });
  assert.equal(job.state, "succeeded");

  // Now the links, each from two sides.
  const journal = new Journal(s.host.store);
  const release = s.book.report(parts[0]!.planDigest)!.job;
  const receipts = journal.read(release);
  const events = s.ledger.journal.events("demo-gefi");
  for (const [index, part] of parts.entries()) {
    const worker = index === 0 ? "worker-a" : "worker-b";
    const document = s.book.document(part.planDigest) as any;
    const file = s.book.evidence(part.planDigest) as any;
    // Plan digest, target, body and artifact, against the ledger of the policy and the manifest of the build.
    assert.equal(digest(document), part.planDigest);
    assert.equal(document.ref, s.refs[worker]);
    assert.equal(document.artifact_digest, s.world.manifest.components.find((item) => item.worker === worker)!.bundle_sha256);
    const steps = s.ledger.stepsOf(part.planDigest);
    assert.deepEqual(steps.map((item) => [item.state, item.grant.operation, item.grant.before_digest, item.grant.body_digest]), document.steps.map((item: any) => ["done", item.operation, item.state_digest, item.body_digest]));
    assert.equal(file.approval.approvalId, approvals[index]);
    // The state that was seen before each command, and the request that went out.
    assert.deepEqual(file.steps.map((item: any) => item.observed), document.steps.map((item: any) => item.state_digest));
    assert.equal(file.steps[0].body, document.steps[0].body_digest);
    const [upload] = s.uploads.filter((item) => item.url.includes(`/scripts/${worker}/`));
    assert.ok(upload !== undefined && new URL(upload.url).search === "?bindings_inherit=strict");
    // The version that the provider made is the one in the receipts, in the ledger and in service.
    const version = versionRef({ ...s.place, nativeId: worker }, s.serves(worker)[0]!.version_id);
    assert.deepEqual([file.steps[0].version, steps[0]!.version, s.old(worker)], [version, version, version]);
    assert.equal(document.steps[2].body_digest, bodyDigest(deploymentBody([{ version: "$step:0", percent: 100 }])));
    assert.equal(document.desired_state_digest, servingDigest(worker, [{ version: "$step:0", percent: 100 }]));
    // Each command has a receipt before it and a readback after it.
    const mine = receipts.filter((item) => item.change === part.ref);
    assert.equal(mine.filter((item) => item.to === "dispatched").length, 3);
    assert.ok(file.steps.every((item: any) => /^[0-9a-f]{64}$/.test(item.readBack)));
    assert.deepEqual([file.complete, file.state, file.unresolved], [true, "verified", []]);
    // The audit of the policy names the same plan and the same approval.
    const sent = events.filter((item) => item.event === "step_sent" && item.plan_digest === part.planDigest);
    assert.deepEqual(sent.map((item) => [item.outcome, item.approval_id]), Array(3).fill(["allowed", approvals[index]]));
  }
  // The last receipt closes both chains.
  assert.equal(new Set(audits).size, audits.length);
  assert.match(s.ledger.journal.verify("demo-gefi")!, /^[0-9a-f]{64}$/);
  assert.equal(audits.every((id) => /^audit-/.test(id)), true);
  assert.equal((s.book.evidence(parts[1]!.planDigest) as any).head, receipts.at(-1)!.digest);
  t.diagnostic(JSON.stringify({ requests: n, receipts: receipts.length, auditEvents: events.length, reads: s.calls.filter((id) => !/create$/.test(id)).length, commands: s.effects().length }));
});
