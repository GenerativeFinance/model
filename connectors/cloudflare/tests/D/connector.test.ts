// A release of two Workers through the joined connector: Session A's `invoke`, Session B's policy and ledger, this
// session's plans and handler, and Session F's simulated provider. integration: mock
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { test } from "node:test";
import { approvalSubjectDigest, createConnector, createHostContext, OPERATIONS } from "../../index.ts";
import type { Clock, ConnectorError, HandlerScope, HostContext, Ports, ProviderRequest, Result, TransportPort } from "../../index.ts";
import { Credentials } from "../../identity/credentials.ts";
import { References, resourceKey } from "../../identity/profile.ts";
import { SyntheticVault } from "../../identity/vault.ts";
import { digest, sha256 } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import type { ChangePlan, Inventory, Observed } from "../../plans/plan.ts";
import { compilePlan, stateDigest } from "../../plans/plan.ts";
import { validatePlan } from "../../plans/validate.ts";
import { ConnectorAuthority } from "../../policy/connector.ts";
import { Keyring } from "../../policy/keyring.ts";
import { Ledger } from "../../policy/ledger.ts";
import { ceiling } from "../../policy/operations.ts";
import { World } from "../../release/certification/world.ts";
import { ReleaseBook, versionRef } from "../../release/connector.ts";
import type { Part } from "../../release/connector.ts";
import { MemoryStore } from "../../release/journal.ts";
import { treeDigest } from "../../release/manifest.ts";
import type { File } from "../../release/manifest.ts";
import { SimulatedProvider } from "../../simulator/provider.ts";
import type { Scenario } from "../../simulator/provider.ts";
import { SimulatedTransport, sessionClock } from "../../simulator/transport.ts";
import { ACCOUNT, fakeUuid, ZONE } from "../../simulator/world.ts";
import { KEYS, profileOf, sign } from "../B/world.ts";
import { copy, refuses } from "./helpers.ts";

const WORKERS = ["worker-a", "worker-b"] as const;
const LOCAL: Readonly<Record<string, string>> = { "worker-a": "ref-a", "worker-b": "ref-b" };
const iso = (seconds: number): string => new Date(seconds * 1000).toISOString().replace(".000Z", "Z");
const why = (result: Result): string => (result.status === "error" ? `${result.error.code}/${result.error.reason}` : result.status);

function stack(faults: Scenario["faults"] = []) {
  const provider = new SimulatedProvider({ name: "release", seed: 1, faults });
  const { collections } = provider.world;
  // The shared world has one Worker. The second one is a copy of it with its own versions.
  for (const name of ["scripts", "script_settings"]) collections.get(name)!.push({ ...copy(collections.get(name)!.find((r) => r.account === ACCOUNT.a)!), id: "worker-b" });
  for (const name of ["versions", "deployments"]) {
    collections.get(name)!.push(...collections.get(name)!.filter((r) => r.account === ACCOUNT.a).map((r) => JSON.parse(
      JSON.stringify({ ...r, parent: "worker-b" }).replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, (id) => fakeUuid(`b of ${id}`)))));
  }
  const clock: Clock = sessionClock();
  const seconds = (): number => Math.floor(clock.now() / 1000);
  const ledger = new Ledger(":memory:", new Keyring(KEYS), seconds);
  ledger.releaseHalt(sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: ledger.status().halt_seq }));
  const profile = profileOf("demo-gefi", "dev", (p: any) => {
    p.account.id = ACCOUNT.a;
    p.zones[0].id = ZONE.a;
    p.resources = WORKERS.map((id) => ({ alias: id, label: id, kind: "worker", id, zone: null, access: "modify" }));
  });
  ledger.activateProfile(sign("issuer", profile));
  const vault = new SyntheticVault();
  for (const { role, handle } of profile.vault) {
    const permissions = [...ceiling(role, "dev")] as string[];
    const known = new Set(vault.canaries());
    vault.put({ handle, type: "account_token", project: profile.project, environment: "dev", role, account: ACCOUNT.a, zones: [ZONE.a], permissions, not_before: seconds() - 60, expires_at: seconds() + 86_400 } as never);
    provider.world.tokens.set(vault.canaries().find((value: string) => !known.has(value))!, { permissions: new Set(permissions), accounts: new Set([ACCOUNT.a]), zones: new Set([ZONE.a]), expiresAt: null, kind: "account", status: "active" } as never);
  }
  const references = new References(randomBytes(32));
  const credentials = new Credentials(vault, { verify: async () => ({ status: "active", expires_at: null }) } as never, { lowestUsable: (handle: string) => ledger.lowestUsable(handle) }, seconds);
  const authority = new ConnectorAuthority({ ledger, references, credentials, clock: seconds, operations: OPERATIONS, approvalSubjectDigest });
  const refs = Object.fromEntries(references.all(profile).flatMap((r) => (r.type === "resource" ? [[r.resource.alias, r.ref]] : [])));

  // The inventory: the rehearsal world, with the references and the versions that this stack has.
  const world = new World();
  const theirs = (seen: Observed | null): Observed | null => {
    const label = WORKERS.find((item) => seen !== null && LOCAL[item] === seen.ref);
    if (label === undefined) return seen;
    const now = collections.get("deployments")!.filter((r) => r.account === ACCOUNT.a && r.parent === label).at(-1)!;
    const active = (now.body["versions"] as JsonObject[]).map((v) => ({ version: versionRef({ accountId: ACCOUNT.a, nativeId: label }, String(v["version_id"])), percent: v["percentage"]! }));
    return { ...seen!, ref: refs[label]!, dependents: [], state: { ...(seen!.state as JsonObject), active } };
  };
  const local = (ref: string): string => LOCAL[WORKERS.find((item) => refs[item] === ref) ?? ""] ?? ref;
  const inventory: Inventory = {
    observe: (ref) => theirs(world.cloud.observe(local(ref))),
    named: (kind, name) => theirs(world.cloud.named(kind, name)),
    versions: (ref) => {
      const { active } = theirs(world.cloud.observe(local(ref)))!.state as unknown as { active: { version: string }[] };
      return world.cloud.versions(local(ref)).map((item) => ({ ...item, version: active[0]!.version }));
    },
  };
  world.now = iso(seconds());
  const compile = (traffic: readonly number[] = [100], edit: (changes: any[]) => void = () => undefined): ChangePlan => {
    const changes: any[] = copy(world.releaseOf(traffic)).map((item: any) => {
      const ref = refs[item.desired.worker]!;
      return { region: null, estimate: { microusd: 1000, source: "synthetic-rates" }, restore: null, retention: null, ...item, ref, dependsOn: item.dependsOn === undefined ? [] : [refs["worker-a"]], baseDigest: stateDigest(inventory.observe(ref)!) };
    });
    edit(changes);
    return compilePlan({
      project: "demo-gefi", environment: "dev", account: "acct-a", actor: "planner", manager: "connector:demo", source: { kind: "manual", digest: null }, artifactDigest: world.manifest.manifest_digest,
      costCeilingMicrousd: 500_000, dataRecoveryPlan: null, createdAt: world.now, expiresAt: iso(seconds() + 7200), changes,
    }, inventory);
  };
  const check = (plan: ChangePlan) => validatePlan(plan, inventory, world.policy, world.now, world.preflights());

  // The host records signed approvals, so it knows which plans have one.
  const recorded = new Map<string, string>();
  const book = new ReleaseBook(new MemoryStore(), (planDigest) => recorded.has(planDigest) && !ledger.withdrawn("approval", recorded.get(planDigest)!));
  const site = { profileDigest: digest(profile), target: null, resourceKey: (ref: string) => resourceKey(profile, profile.resources.find((r) => refs[r.alias] === ref)!) };
  const published = (plan = compile()): readonly Part[] => book.publish(plan, check(plan), inventory, world.built, world.release, site);
  const context = createHostContext(authority.contextFor({ kind: "agent", id: "demo-gefi-agent" } as never, "task-one", "session-one", "demo-gefi", "dev"));
  const uploads: ProviderRequest[] = [];
  const through = new SimulatedTransport(provider);
  const transport: TransportPort = { integration: "mock", send: (request, signal) => {
    if (request.operationId !== "workers.versions.create") return through.send(request, signal);
    uploads.push(request);
    // Cloudflare documents `bindings_inherit`. Session F's simulator does not know it yet and would refuse the request.
    const url = new URL(request.url);
    url.searchParams.delete("bindings_inherit");
    return through.send({ ...request, url: url.href }, signal);
  } };
  const withdraw = (part: Part): void => ledger.withdraw(sign("operator", { contract: "gefi.cloudflare.withdrawal.v1", node: "approval", identity: recorded.get(part.planDigest)! }));
  const ports: Ports = { ...authority.ports, transport, handlers: book.handlers, plans: book.plans };
  const connector = createConnector({ clock, enabledOperations: ["workers.versions.create", "workers.deployments.create"] });
  let number = 0;
  const approve = (part: Part): string => {
    const id = `approval-${++number}`;
    const plan = book.document(part.planDigest)!;
    recorded.set(part.planDigest, ledger.recordApproval(sign("reviewer", {
      contract: "gefi.cloudflare.approval.v1", approval_id: id, nonce: digest(id).slice(0, 32), principal: { kind: "agent", id: "demo-gefi-agent" }, task: "task-one", project: "demo-gefi", environment: "dev",
      profile_digest: plan["profile_digest"], operation: "deploy", resource_key: plan["resource_key"], expected_state_digest: plan["base_state_digest"], plan_digest: part.planDigest, artifact_digest: part.bundleDigest,
      max_cost_microusd: 1000, policy_epoch: ledger.status().epoch, issued_at: iso(seconds()), expires_at: iso(seconds() + 900),
    } as never)));
    return id;
  };
  const deploy = (part: Part, approvalRef: string, more: object = {}): Promise<Result> => connector.invoke(context, {
    tool: "cf_deploy",
    input: {
      requestId: `00000000-0000-4000-8000-${String(++number).padStart(12, "0")}`, profile: "demo-gefi", env: "dev", version: 1, deadlineMs: 5000,
      planDigest: part.planDigest, bundleDigest: part.bundleDigest, approvalRef, idempotencyKey: `key-${part.planDigest.slice(0, 32)}`, ...more,
    },
  }, ports);
  const serves = (worker: string): Json => collections.get("deployments")!.filter((r) => r.account === ACCOUNT.a && r.parent === worker).at(-1)!.body["versions"] as Json;
  const effects = (): string[] => provider.effects.map((item: any) => item.operation);
  const healthy = (part: Part): string => book.confirm(part.planDigest, { ok: true, release: world.release });
  return { provider, ledger, world, inventory, book, site, compile, check, published, approve, deploy, withdraw, uploads, serves, effects, healthy };
}
const RELEASED = ["release.post.versions", "release.post.deployments"];

test("two Workers, two approvals: nothing is sent until both are there, and the second waits for the health of the first", async () => {
  const s = stack();
  const [a, b] = s.published() as [Part, Part];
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
  assert.equal(s.book.confirm(a.planDigest, { ok: false }), "readback_not_ok");
  assert.equal(why(await s.deploy(b, second)), "conflict/in_progress");
  assert.equal(s.healthy(a), "match");
  assert.equal(why(await s.deploy(b, second)), "partial");
  assert.deepEqual(s.effects(), [...RELEASED, ...RELEASED]);
  assert.deepEqual((s.serves("worker-b") as JsonObject[]).map((item) => item["percentage"]), [100]);
  s.ledger.journal.verify("demo-gefi");
});

test("a repeated call returns the stored answer and sends nothing", async () => {
  const s = stack();
  const [a, b] = s.published() as [Part, Part];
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
  const [a, b] = s.published() as [Part, Part];
  s.approve(a);
  const second = s.approve(b);
  assert.match(why(await s.deploy(a, second)), /^denied\/approval_/);
  assert.match(why(await s.deploy({ ...a, bundleDigest: b.bundleDigest }, second)), /^denied\/approval_/);
  assert.deepEqual(s.effects(), []);
});

test("a withdrawn approval of the second Worker holds back the first", async () => {
  const s = stack();
  const [a, b] = s.published() as [Part, Part];
  const first = s.approve(a);
  s.approve(b);
  s.withdraw(b);
  assert.equal(why(await s.deploy(a, first)), "denied/approval_required");
  assert.equal(s.provider.calls.length, 0);
});

test("another deployment or a newer upload in the meantime stops the call before anything is sent", async () => {
  for (const change of ["deployment", "upload"] as const) {
    const s = stack();
    const [a, b] = s.published() as [Part, Part];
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

test("a lost answer is unknown, nothing is sent again, and the other Worker stays where it is", async () => {
  for (const operation of RELEASED) {
    const s = stack([{ kind: "lost_acknowledgement", operation }]);
    const [a, b] = s.published() as [Part, Part];
    const first = s.approve(a);
    const second = s.approve(b);
    assert.equal(why(await s.deploy(a, first)), "unknown_effect/mutation_outcome_unknown", operation);
    const sent = s.effects().length;
    assert.equal((await s.deploy(a, first)).status, "error");
    assert.equal(why(await s.deploy(b, second)), "conflict/in_progress");
    assert.equal(s.healthy(a), "not_deployed");
    assert.equal(s.effects().length, sent);
  }
});

test("a halt stops the release between two Workers", async () => {
  const s = stack();
  const [a, b] = s.published() as [Part, Part];
  const first = s.approve(a);
  const second = s.approve(b);
  await s.deploy(a, first);
  s.healthy(a);
  s.ledger.engageHalt();
  assert.equal((await s.deploy(b, second)).status, "error");
  assert.deepEqual(s.effects(), RELEASED);
});

test("the upload holds exactly the bytes of the plan and takes over bindings and secrets by name", async () => {
  const s = stack();
  const [a, b] = s.published() as [Part, Part];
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
  const plan = s.compile();
  const args = [s.inventory, s.world.built, s.world.release, s.site] as const;
  refuses("validation_failed", () => s.book.publish(plan, { ...s.check(plan), valid: false }, ...args));
  refuses("validation_failed", () => s.book.publish(plan, { ...s.check(plan), planDigest: digest("x") }, ...args));
  const slow = s.compile([10, 100]);
  refuses("gradual_rollout_unsupported", () => s.book.publish(slow, s.check(slow), ...args));
  const other = s.world.built.map((item) => ({ ...item, bundle: item.bundle.slice(0, 1).map((file) => ({ ...file, bytes: new Uint8Array([1]) })) }));
  refuses("artifact_differs", () => s.book.publish(plan, s.check(plan), s.inventory, other, s.world.release, s.site));
  refuses("artifact_differs", () => s.book.publish(plan, s.check(plan), s.inventory, [], s.world.release, s.site));
  const rebound: Inventory = { ...s.inventory, versions: (ref) => s.inventory.versions(ref).map((item) => ({ ...item, bindings: [] })) };
  refuses("binding_change_unsupported", () => s.book.publish(plan, s.check(plan), rebound, s.world.built, s.world.release, s.site));
  const kv = s.world.plan([{ ref: "ref-kv", kind: "kv_namespace", action: "update", desired: { name: "cache-b" } }]);
  const rollback = { ...plan.changes[0]!, action: "rollback" as const };
  const { planDigest: _, ...rest } = { ...plan, changes: [rollback] };
  const back = { ...rest, planDigest: digest(rest) } as ChangePlan;
  refuses("connector_plan_unsupported", () => s.book.publish(back, { ...s.check(plan), planDigest: back.planDigest }, ...args));
  refuses("connector_plan_unsupported", () => s.book.publish(kv, { ...s.check(plan), planDigest: kv.planDigest, valid: true }, ...args));
});

test("a build that the version endpoint cannot take in full is refused", () => {
  const s = stack();
  const text = new TextDecoder().decode(s.world.built[0]!.config);
  const publish = (config: string, bundle: readonly File[] = s.world.built[0]!.bundle, planned?: Json) => {
    const files = { ...s.world.built[0]!, config: new TextEncoder().encode(config), bundle };
    const plan = s.compile([100], (changes) => {
      Object.assign(changes[0].desired, { configDigest: sha256(files.config), bundleDigest: treeDigest(bundle) }, planned === undefined ? {} : { bindings: planned });
    });
    const valid = { ...s.check(plan), valid: true };
    return s.book.publish(plan, valid, s.inventory, [files, s.world.built[1]!], s.world.release, s.site);
  };
  assert.equal(publish(text).length, 2);
  const edited = (more: object): string => JSON.stringify({ ...JSON.parse(text), ...more });
  for (const more of [{ placement: { mode: "smart" } }, { limits: { cpu_ms: 50 } }, { assets: { directory: "x" } }]) refuses("upload_setting_unsupported", () => publish(edited(more)));
  refuses("main_module_missing", () => publish(edited({ main: "src/other.ts" })));
  refuses("compatibility_date_missing", () => publish(edited({ compatibility_date: undefined })));
  refuses("artifact_differs", () => publish(edited({ name: "worker-z" })));
  refuses("artifact_differs", () => publish(edited({ d1_databases: [] })));
  refuses("module_type_unknown", () => publish(text, [...s.world.built[0]!.bundle, { path: "tool.exe", bytes: new Uint8Array([1]) }]));
  const plan = s.compile();
  const wrongConfig = [{ ...s.world.built[0]!, config: new TextEncoder().encode(edited({ vars: {} })) }, s.world.built[1]!];
  refuses("artifact_differs", () => s.book.publish(plan, s.check(plan), s.inventory, wrongConfig, s.world.release, s.site));
  const unseen: Inventory = { ...s.inventory, versions: () => [] };
  refuses("binding_change_unsupported", () => s.book.publish(plan, s.check(plan), unseen, s.world.built, s.world.release, s.site));
});

test("a plan is given only to its own project, and a finished one also after its approval is gone", async () => {
  const s = stack();
  const [a, b] = s.published() as [Part, Part];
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
  assert.equal(s.book.confirm(digest("unknown"), {}), "not_deployed");
});

/** The handler alone, with provider answers that the simulator never gives. */
test("answers that leave a question open stop the handler before it sends anything more", async () => {
  const target = { ref: "", kind: "worker", nativeId: "worker-a", accountId: ACCOUNT.a };
  const day = (n: number): string => `2025-12-0${n}T00:00:00Z`;
  const old = { id: "d1", created_on: day(1), versions: [{ version_id: "v1", percentage: 100 }] };
  const made = { id: "d2", created_on: day(2), versions: [{ version_id: "new", percentage: 100 }] };
  const full = { complete: true, gaps: [] as string[], nextCursor: null };
  const attempt = async (over: {
    deployments?: unknown[]; after?: unknown[]; versions?: unknown[]; coverage?: object; uploaded?: Json; target?: object | null; input?: object;
  }): Promise<{ reason: string; sent: string[] }> => {
    const s = stack();
    const [a] = s.published() as [Part, Part];
    const sent: string[] = [];
    const scope = {
      resolve: () => (over.target === null ? undefined : { ...target, ...over.target }),
      gateway: {
        list: async (operation: string, _: unknown, __: unknown, project: (item: unknown) => { value: unknown }) => {
          const items = operation === "workers.versions.list" ? over.versions ?? [{ id: "v1", number: 1 }]
            : sent.length === 2 ? over.after ?? [made, old] : over.deployments ?? [old];
          return { items: items.map((item) => project(item).value), coverage: { ...full, ...over.coverage } };
        },
        mutate: async (operation: string) => {
          sent.push(operation);
          return { value: over.uploaded === undefined ? { id: "new" } : over.uploaded, revision: null, gaps: [] };
        },
      },
    } as unknown as HandlerScope;
    const reason = await s.book.handlers.cf_deploy!({ planDigest: a.planDigest, bundleDigest: a.bundleDigest, ...over.input } as never, scope).then(() => "done", (error: ConnectorError) => error.reason);
    assert.equal(s.healthy(a), reason === "done" ? "match" : "not_deployed");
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
  for (const uploaded of [null, {}, { id: 7 }]) assert.deepEqual(await attempt({ uploaded }), { reason: "provider_schema_changed", sent: both.slice(0, 1) });
  assert.deepEqual(await attempt({ after: [old] }), { reason: "source_changed", sent: both });
});
