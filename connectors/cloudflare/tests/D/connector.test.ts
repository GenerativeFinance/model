// Releases and settings through the joined connector. integration: mock
import assert from "node:assert/strict";
import { test } from "node:test";
import type { ConnectorError, HandlerScope, HostContext } from "../../index.ts";
import { digest, sha256 } from "../../plans/core.ts";
import type { Json } from "../../plans/core.ts";
import { ReleaseBook } from "../../release/connector.ts";
import type { Part } from "../../release/connector.ts";
import { treeDigest } from "../../release/manifest.ts";
import type { File } from "../../release/manifest.ts";
import { ACCOUNT, fakeUuid } from "../../simulator/world.ts";
import { refuses } from "./helpers.ts";
import { stack, why } from "./stack.ts";

const RELEASED = ["release.post.versions", "release.post.deployments"];

test("two Workers, two approvals: nothing is sent until both are there, and the second waits for the health of the first", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  assert.notEqual(a.planDigest, b.planDigest);
  const first = s.approve(a);
  assert.equal(why(await s.deploy(a, first)), "denied/approval_required");
  assert.equal(s.provider.calls.length, 0);
  const second = s.approve(b);
  assert.equal(why(await s.deploy(b, second)), "conflict/in_progress");
  assert.equal(s.provider.calls.length, 0);
  // Coming too early has used up neither approval.
  const done = await s.deploy(a, first);
  assert.equal(done.status, "partial", why(done));
  assert.equal(done.integration, "mock");
  assert.deepEqual(done.status === "partial" && done.coverage.gaps, ["health_not_checked"]);
  assert.deepEqual(s.effects(), RELEASED);
  assert.equal(why(await s.deploy(b, second)), "conflict/in_progress");
  assert.equal(await s.healthy(b), "not_deployed");
  assert.equal(await s.healthy(a), "match");
  assert.equal(await s.healthy(a), "match");
  assert.equal(why(await s.deploy(b, second)), "partial");
  assert.deepEqual(s.effects(), [...RELEASED, ...RELEASED]);
  assert.deepEqual(s.serves("worker-b").map((item) => item.percentage), [100]);
  assert.equal(await s.healthy(b), "match");
  assert.equal(s.book.report(a.planDigest)!.state, "verified");
  s.ledger.journal.verify("demo-gefi");
});

test("a wrong answer on the health check ends the release, and the second Worker stays where it is", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  const first = s.approve(a);
  const second = s.approve(b);
  await s.deploy(a, first);
  assert.equal(await s.book.confirm(a.planDigest, { ok: false }), "readback_not_ok");
  assert.equal(await s.healthy(a), "not_deployed"); // A better answer later changes nothing.
  assert.equal(why(await s.deploy(b, second)), "stale/source_changed");
  assert.deepEqual(s.effects(), RELEASED);
  assert.equal(s.book.knownGood().size, 0);
});

test("a repeated call returns the stored answer and sends nothing", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  const done = await s.deploy(a, first);
  assert.equal(done.status, "partial", why(done));
  const again = await s.deploy(a, first);
  assert.deepEqual([again.status, (again as any).data], [done.status, (done as any).data]);
  assert.deepEqual(s.effects(), RELEASED);
});

test("the approval of one Worker does not work for the other", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  s.approve(a);
  const second = s.approve(b);
  assert.match(why(await s.deploy(a, second)), /^denied\/approval_/);
  assert.match(why(await s.deploy({ ...a, bundleDigest: b.bundleDigest }, second)), /^denied\/approval_/);
  assert.deepEqual(s.effects(), []);
});

test("a withdrawn approval of the second Worker holds back the first", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  s.withdraw(b);
  assert.equal(why(await s.deploy(a, first)), "denied/approval_required");
  assert.equal(s.provider.calls.length, 0);
});

test("another deployment or a newer upload in the meantime stops the call before anything is sent", async () => {
  for (const change of ["deployment", "upload"] as const) {
    const s = stack();
    const [a, b] = s.publish() as [Part, Part];
    const first = s.approve(a);
    s.approve(b);
    const list = s.provider.world.collections;
    if (change === "upload") {
      const newest = list.get("versions")!.findLast((r) => r.account === ACCOUNT.a && r.parent === "worker-a")!;
      list.get("versions")!.push({ ...newest, id: fakeUuid("other"), body: { ...newest.body, id: fakeUuid("other"), number: 99 } });
    } else {
      const old = list.get("deployments")!.find((r) => r.account === ACCOUNT.a && r.parent === "worker-a")!;
      list.get("deployments")!.push({ ...old, id: fakeUuid("other"), body: { ...old.body, id: fakeUuid("other"), created_on: new Date(s.provider.now() + 1000).toISOString() } });
    }
    assert.equal(why(await s.deploy(a, first)), "stale/source_changed", change);
    assert.deepEqual(s.effects(), []);
  }
});

test("a lost answer to an upload stays unknown, nothing is sent again, and the other Worker stays where it is", async () => {
  const s = stack({ faults: [{ kind: "lost_acknowledgement", operation: RELEASED[0]! }] });
  const [a, b] = s.publish() as [Part, Part];
  const first = s.approve(a);
  const second = s.approve(b);
  assert.equal(why(await s.deploy(a, first)), "unknown_effect/mutation_outcome_unknown");
  for (const attempt of [1, 2]) assert.equal((await s.deploy(a, first, attempt)).status, "error");
  assert.equal(why(await s.deploy(b, second)), "stale/source_changed");
  assert.equal(await s.healthy(a), "not_deployed");
  assert.deepEqual(s.effects(), RELEASED.slice(0, 1));
  assert.deepEqual(s.book.report(a.planDigest)!.unresolved, [`${s.refs["worker-a"]} upload`]);
});

test("a lost answer to a deployment is settled by reading, without a second command", async () => {
  const s = stack({ faults: [{ kind: "lost_acknowledgement", operation: RELEASED[1]! }] });
  const [a, b] = s.publish() as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  assert.equal(why(await s.deploy(a, first)), "partial");
  assert.equal(await s.healthy(a), "match");
  assert.deepEqual(s.effects(), RELEASED);
});

test("a halt stops the release between two Workers", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  const first = s.approve(a);
  const second = s.approve(b);
  await s.deploy(a, first);
  await s.healthy(a);
  s.ledger.engageHalt();
  assert.equal((await s.deploy(b, second)).status, "error");
  assert.deepEqual(s.effects(), RELEASED);
});

test("the upload holds exactly the bytes of the plan and takes over bindings and secrets by name", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  await s.deploy(a, first);
  const { url, body } = s.uploads[0]!;
  assert.equal(new URL(url).searchParams.get("bindings_inherit"), "strict");
  const text = Buffer.from(body!).toString("utf8");
  const metadata = JSON.parse(text.split("\r\n\r\n")[1]!.split("\r\n--")[0]!);
  assert.deepEqual(metadata, {
    main_module: "index.js", compatibility_date: "2025-12-01", compatibility_flags: [], keep_bindings: ["secret_text", "secret_key"],
    bindings: [{ type: "inherit", name: "DB" }, { type: "inherit", name: "JOBS" }, { type: "plain_text", name: "MODE", text: "demo" }],
  });
  for (const code of ["export default 'api 2';", "export const a = 2;"]) assert.ok(text.includes(code));
});

test("a plan is published only when this path can carry it out in full", () => {
  const s = stack();
  const plan = s.compile(s.releaseOf());
  refuses("gradual_rollout_unsupported", () => s.publish(s.releaseOf([10, 100])));
  const other = s.world.built.map((item) => ({ ...item, bundle: item.bundle.slice(0, 1).map((file) => ({ ...file, bytes: new Uint8Array([1]) })) }));
  refuses("artifact_differs", () => s.book.publish(plan, { ...s.extras, built: other }));
  refuses("artifact_differs", () => s.book.publish(plan, { ...s.extras, built: [] }));
  refuses("artifact_differs", () => s.book.publish(plan, { built: s.world.built }));
  refuses("artifact_differs", () => s.book.publish(plan, { built: s.world.built, identity: { ...s.world.release, manifest_digest: digest("x") } }));
  const rebound = new ReleaseBook({ ...s.host, inventory: { ...s.inventory, versions: (ref) => s.inventory.versions(ref).map((item) => ({ ...item, bindings: [] })) } });
  refuses("binding_change_unsupported", () => rebound.publish(plan, s.extras));
  const back = s.wanted([{ ref: s.refs["worker-a"], kind: "worker", action: "rollback", desired: { worker: "worker-a", version: s.old("worker-a") } }]);
  refuses("rollback_unsupported", () => s.publish(back));
  refuses("rollback_unsupported", () => s.publish(s.releaseOf(), digest("job")));
});

test("a build that the version endpoint cannot take in full is refused", () => {
  const s = stack();
  const text = new TextDecoder().decode(s.world.built[0]!.config);
  const publish = (config: string, bundle: readonly File[] = s.world.built[0]!.bundle, planned?: Json) => {
    const files = { ...s.world.built[0]!, config: new TextEncoder().encode(config), bundle };
    const plan = s.compile(s.releaseOf([100], (changes) => {
      Object.assign(changes[0].desired, { configDigest: sha256(files.config), bundleDigest: treeDigest(bundle) }, planned === undefined ? {} : { bindings: planned });
    }));
    return s.book.publish(plan, { ...s.extras, built: [files, s.world.built[1]!] });
  };
  assert.equal(publish(text).length, 2);
  const edited = (more: object): string => JSON.stringify({ ...JSON.parse(text), ...more });
  for (const more of [{ placement: { mode: "smart" } }, { limits: { cpu_ms: 50 } }, { assets: { directory: "x" } }]) refuses("upload_setting_unsupported", () => publish(edited(more)));
  refuses("main_module_missing", () => publish(edited({ main: "src/other.ts" })));
  refuses("compatibility_date_missing", () => publish(edited({ compatibility_date: undefined })));
  refuses("artifact_differs", () => publish(edited({ name: "worker-z" })));
  refuses("artifact_differs", () => publish(edited({ d1_databases: [] })));
  refuses("module_type_unknown", () => publish(text, [...s.world.built[0]!.bundle, { path: "tool.exe", bytes: new Uint8Array([1]) }]));
  const wrongConfig = [{ ...s.world.built[0]!, config: new TextEncoder().encode(edited({ vars: {} })) }, s.world.built[1]!];
  refuses("artifact_differs", () => s.book.publish(s.compile(s.releaseOf()), { ...s.extras, built: wrongConfig }));
  const unseen = new ReleaseBook({ ...s.host, inventory: { ...s.inventory, versions: () => [] } });
  refuses("binding_change_unsupported", () => unseen.publish(s.compile(s.releaseOf()), s.extras));
});

test("a plan is given only to its own project, and a finished one also after its approval is gone", async () => {
  const s = stack();
  const [a, b] = s.publish() as [Part, Part];
  const own = { project: "demo-gefi" } as HostContext;
  assert.equal(await s.book.plans.get(own, digest("unknown")), null);
  const first = s.approve(a);
  s.approve(b);
  assert.notEqual(await s.book.plans.get(own, a.planDigest), null);
  assert.equal(await s.book.plans.get({ project: "other" } as HostContext, a.planDigest), null);
  await s.deploy(a, first);
  s.withdraw(b);
  assert.notEqual(await s.book.plans.get(own, a.planDigest), null);
  await assert.rejects(s.book.plans.get(own, b.planDigest), { reason: "approval_required" });
  assert.equal(await s.book.confirm(digest("unknown"), {}), "not_deployed");
  assert.equal(s.book.document(digest("unknown")), null);
  assert.equal(s.book.report(digest("unknown")), null);
  assert.equal(s.book.evidence(digest("unknown")), null);
});

/** The handler alone, with provider answers that the simulator never gives. */
test("answers that leave a question open stop the handler before it sends anything more", async () => {
  const target = { ref: "", kind: "worker", nativeId: "worker-a", accountId: ACCOUNT.a, env: "dev" };
  const day = (n: number): string => `2025-12-0${n}T00:00:00Z`;
  const old = { id: "d1", created_on: day(1), versions: [{ version_id: "v1", percentage: 100 }] };
  const made = { id: "d2", created_on: day(2), versions: [{ version_id: "new", percentage: 100 }] };
  const full = { complete: true, gaps: [] as string[], nextCursor: null };
  const attempt = async (over: {
    deployments?: unknown[]; after?: unknown[]; versions?: unknown[]; coverage?: object; uploaded?: Json; unlisted?: boolean; target?: object | null; input?: object;
  }): Promise<{ reason: string; sent: string[] }> => {
    const s = stack();
    const [a, b] = s.publish() as [Part, Part];
    const sent: string[] = [];
    s.approve(a);
    s.approve(b);
    const scope = {
      context: { project: "demo-gefi" },
      resolve: () => (over.target === null ? undefined : { ...target, ...over.target }),
      gateway: {
        list: async (operation: string, _: unknown, __: unknown, project: (item: unknown) => { value: unknown }) => {
          const items = operation === "workers.versions.list" ? [...(sent.length > 0 && over.unlisted !== true ? [{ id: "new", number: 99 }] : []), ...(over.versions ?? [{ id: "v1", number: 1 }])]
            : sent.length === 2 ? over.after ?? [made, old] : over.deployments ?? [old];
          const named = JSON.parse(JSON.stringify(items).replaceAll('"v1"', JSON.stringify(s.serves("worker-a")[0]!.version_id))) as unknown[];
          return { items: named.map((item) => project(item).value), coverage: { ...full, ...over.coverage } };
        },
        mutate: async (operation: string) => {
          sent.push(operation);
          return { value: over.uploaded === undefined ? { id: "new" } : over.uploaded, revision: null, gaps: [] };
        },
      },
    } as unknown as HandlerScope;
    const reason = await s.book.handlers.cf_deploy!({ planDigest: a.planDigest, bundleDigest: a.bundleDigest, ...over.input } as never, scope).then(() => "done", (error: ConnectorError) => error.reason);
    assert.equal(await s.healthy(a), reason === "done" ? "match" : "not_deployed");
    return { reason, sent };
  };
  const both = ["workers.versions.create", "workers.deployments.create"];
  assert.deepEqual(await attempt({}), { reason: "done", sent: both });
  // A long history is fine while the newest entry visibly comes first.
  assert.deepEqual(await attempt({ deployments: [old, { ...old, id: "d0", created_on: "2025-11-01T00:00:00Z" }], versions: [{ id: "v1", number: 2 }, { id: "v0", number: 1 }], coverage: { complete: false } }), { reason: "done", sent: both });
  const before: readonly [Parameters<typeof attempt>[0], string][] = [
    [{ input: { planDigest: digest("unknown") } }, "plan_changed"],
    [{ input: { bundleDigest: digest("other") } }, "plan_changed"],
    [{ target: null }, "resource_not_assigned"],
    [{ target: { kind: "queue" } }, "resource_not_assigned"],
    [{ target: { nativeId: "worker-b" } }, "resource_not_assigned"],
    [{ deployments: [] }, "provider_schema_changed"],
    [{ deployments: [{ ...old, created_on: "soon" }] }, "provider_schema_changed"],
    [{ deployments: [{ ...old, versions: null }] }, "provider_schema_changed"],
    [{ deployments: [{ ...old, versions: [{ version_id: "v1", percentage: "100" }] }] }, "provider_schema_changed"],
    [{ deployments: [{ ...old, versions: [{ version_id: "", percentage: 100 }] }] }, "provider_schema_changed"],
    [{ versions: [{ id: "v1", number: "1" }] }, "provider_schema_changed"],
    [{ deployments: [old, { ...old, id: "d0" }] }, "coverage_incomplete"],
    [{ coverage: { gaps: ["later_pages_missing"] } }, "coverage_incomplete"],
    [{ versions: [{ id: "v0", number: 1 }, { id: "v1", number: 2 }], coverage: { complete: false } }, "coverage_incomplete"],
    [{ deployments: [{ ...old, versions: [{ version_id: "v1", percentage: 90 }, { version_id: "v0", percentage: 10 }] }] }, "source_changed"],
  ];
  for (const [over, reason] of before) assert.deepEqual(await attempt(over), { reason, sent: [] }, JSON.stringify(over));
  for (const uploaded of [null, {}, { id: 7 }]) assert.deepEqual(await attempt({ uploaded }), { reason: "mutation_outcome_unknown", sent: both.slice(0, 1) });
  assert.deepEqual(await attempt({ unlisted: true }), { reason: "source_changed", sent: both.slice(0, 1) }); // Session A reports it as unknown.
  assert.deepEqual(await attempt({ after: [old] }), { reason: "mutation_outcome_unknown", sent: both });
});
