/** `node tests/C/transcript-provenance.ts > notes/C/transcripts-provenance.md`. Invented data only. integration: mock */
import { ConnectorError, createConnector, type Reason } from "../../index.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, ManualClock, MockTransport, respond, ZONE_ID } from "../../testing.ts";
import { sha256 } from "../../inventory/canonical.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { History, MemoryStore } from "../../inventory/history.ts";
import { Locator } from "../../inventory/identities.ts";
import { mapSpecialists, readiness, type SpecialistProfile } from "../../inventory/specialists.ts";
import { moduleSetDigest, workerSourceHandler } from "../../workers/read/index.ts";
import { ACCOUNT_A, CANARY, COMMIT, demoCloud, EPOCH, fail, FakeCloud, find, fixedClock, scan, scopeA } from "./cloud.ts";
import { dataset, register, right, specialist } from "./gefi/admission.ts";
import { crosswalk } from "./gefi/crosswalk.ts";

const lines = ["# Transcripts: source, history, provenance", "", "Output of `node tests/C/transcript-provenance.ts` on invented data, `integration: mock`.", ""];
const show = (title: string, value: unknown): void => void lines.push(`## ${title}`, "", "```json", JSON.stringify(value), "```", "");

const code = `export default { note: "${CANARY}" }`;
const build = { modules: { "index.js": sha256(code) }, commit: COMMIT };
const revision = moduleSetDigest(build.modules);
const scope = { ...scopeA(), accounts: [{ alias: "acct-a", id: ACCOUNT_ID, env: "dev" as const, isolation: "dedicated" as const, zones: [{ alias: "zone-a", id: ZONE_ID }] }] };
const cloud = new FakeCloud().list("workers.list", ACCOUNT_ID, [{ id: "worker-a", tag: "t1" }]).list("workers.settings", ACCOUNT_ID, [], "worker-a")
  .list("workers.versions", ACCOUNT_ID, [{ id: "v1", number: 1, annotations: { "workers/commit_hash": COMMIT } }], "worker-a")
  .list("workers.deployments", ACCOUNT_ID, [{ id: "d1", created_on: "2026-01-01T00:00:00Z", versions: [{ version_id: "v1", percentage: 100 }] }], "worker-a");
const { snapshot } = await scan({ cloud, scope });
async function source(served: string, enabled: boolean): Promise<unknown> {
  const body = `--b\r\nContent-Disposition: form-data; name="index.js"\r\nContent-Type: application/javascript+module\r\n\r\n${served}\r\n--b--\r\n`;
  const transport = new MockTransport(() => respond(200, body, { "content-type": "multipart/form-data; boundary=b" }));
  const handlers = workerSourceHandler({ reviewed: () => build, load: () => ({ snapshot, scope }), failure: (reason: Reason) => new ConnectorError(reason), maxAgeMs: 3_600_000 });
  const connector = createConnector({ clock: new ManualClock(20_000), ...(enabled ? { enabledOperations: ["workers.scripts.content"] } : {}) });
  const result = await connector.invoke(demoContext(), { tool: "cf_worker_source", input: { ...common({ deadlineMs: 30_000 }), ref: "ref-a", expectedRevision: revision } }, demoPorts(transport, { handlers }));
  return { answer: result.status === "error" ? { error: result.error.reason } : result.data, provider_requests: transport.requests.length };
}
show("66 success: the deployed source is the reviewed build", await source(code, true));
show("66 mismatch: one byte differs", await source(`${code} `, true));
show("66 denied: the host has not enabled source reads", await source(code, false));

const hour = (n: number): string => new Date(EPOCH + n * 3_600_000).toISOString();
const log = new History({ store: new MemoryStore(), maxAgeMs: 86_400_000 });
const demo = demoCloud();
const take = async (n: number) => (await scan({ cloud: demo, clock: fixedClock(EPOCH + n * 3_600_000) })).snapshot;
const first = await take(0);
const queue = find(first, "queue", "queue-a").ref;
log.append(first);
demo.fault = ({ operation }) => (operation === "queues.list" ? fail("timeout") : undefined);
log.append(await take(1));
demo.fault = () => undefined;
demo.rows("queues.list", ACCOUNT_A).shift();
log.append(await take(2));
show("65 success: one queue over time. Seen, not readable, gone", [-1, 0, 1, 2].map((n) => ({ asked_about: `hour ${n}`, status: log.stateAt(queue, hour(n)).status })));
log.revoke({ ref: queue }, hour(3));
show("65 denied: the same questions after its revocation", [-1, 0, 1, 2].map((n) => ({ asked_about: `hour ${n}`, status: log.stateAt(queue, hour(n)).status })));

const locator = new Locator(new ResourceGraph(first), scopeA());
const handle = { ref: "ref-a", kind: "worker", nativeId: "worker-a", label: "ref-a", profile: "reader", env: "dev" as const, accountId: ACCOUNT_A, zoneId: null };
show("65 denied: a handle of the wrong environment", { dev: locator.locate(handle).status, prod: locator.locate({ ...handle, env: "prod" }).status });

show("67 provenance: requests and answers. No answer permits a use", crosswalk().cases.map(({ request, outcome, revision: used, codes }) => ({ dataset: request.datasetId, use: request.use, cutoff: request.cutoff ?? "now", revision: used, outcome, refusals: [...new Set(codes)] })));

const rights = register();
rights.add(dataset("prices"));
for (const kind of ["storage", "index", "rag"] as const) rights.decide(right("prices", kind));
rights.approve(specialist("prices", "synthetic-specialist", ["retrieval"]));
const digest = "a".repeat(64);
const profile = (owner: string | null): SpecialistProfile => ({
  id: "synthetic-specialist", standing: "original", parent: null, domain: "synthetic", owner, withdrawnAt: null, evaluation: "passed", source: { path: "synthetic.json", pointer: "/0", digest },
  evidence: [{ id: "synthetic-protocol", digest, outcome: "passed", admitted: true }],
  versions: [{ id: "v1", source: { path: "synthetic.json", pointer: "/0", digest }, expectedDigest: digest, engine: { id: "engine.run", path: "engine.py", digest, expectedDigest: digest }, datasets: ["synthetic-prices"] }],
});
const ask = { use: "retrieval", project: "demo-gefi", jurisdiction: "eu" } as const;
const ready = (owner: string | null) => readiness(mapSpecialists(COMMIT, [profile(owner)], { register: rights, project: "demo-gefi" }), rights, "synthetic-specialist", "v1", ask);
show("Specialist with every record", { outcome: ready("team-a").outcome, blockers: ready("team-a").blockers });
show("Specialist without an owner", { outcome: ready(null).outcome, blockers: ready(null).blockers });

const text = lines.join("\n");
if (text.includes(CANARY)) throw new Error("transcript holds a canary");
process.stdout.write(text);
